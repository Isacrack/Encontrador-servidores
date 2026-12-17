"""Consulta asíncrona del estado de servidores Minecraft (Server List Ping).

Estrategia de transporte
------------------------
* Si **dnspython** está disponible (lo instala ``mcstatus``), los nombres de
  dominio se resuelven de forma asíncrona y con tiempo límite estricto, y se
  busca el registro SRV cuando el puerto es el de por defecto. En ese caso la
  conexión TCP va a la IP/destino resuelto y el *handshake* lleva el nombre
  original (imprescindible en proxies tipo BungeeCord/Velocity y servidores con
  SRV). Eso lo hace nuestro cliente ``slp_raw`` porque ``mcstatus`` usa la
  misma dirección para conectar y para el handshake.
* Si no hay resolución previa (IP literal, o dnspython no disponible), se usa
  ``mcstatus`` como cliente principal, con ``slp_raw`` como alternativa si la
  respuesta es atípica.

En ambos casos el resultado siempre es un :class:`ScanResult`: esta capa nunca
propaga excepciones.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .models import DEFAULT_PORT, SamplePlayer, ScanResult, ServerTarget, StatusSnapshot
from .normalize import sanitize_sample
from .slp_raw import SLPError, raw_status

try:  # está en requirements.txt, pero el cliente propio permite seguir sin él
    from mcstatus import JavaServer

    HAVE_MCSTATUS = True
except Exception:  # noqa: BLE001
    JavaServer = None  # type: ignore[assignment]
    HAVE_MCSTATUS = False

SRV_LOOKUP_TIMEOUT = 2.0
DNS_BUDGET = 3.0  # segundos máximos dedicados a DNS/SRV por servidor
PROTOCOL_VERSION = 778  # Minecraft 26.4 (dic. 2026); para el status vale cualquier versión

ResultCallback = Callable[[ScanResult, int, int], Awaitable[None] | None]


class DnsResolutionError(Exception):
    """El dominio no existe o no tiene registros A/AAAA."""


# --------------------------------------------------------------------------- #
# Resolución de nombres / SRV
# --------------------------------------------------------------------------- #
def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_local_name(host: str) -> bool:
    """Nombres que un DNS público no puede resolver (LAN, mDNS, ``localhost``).

    Para ellos se confía en el resolver del sistema operativo.
    """
    lowered = host.rstrip(".").lower()
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    if "." not in lowered:  # nombre de host simple (sin dominio)
        return True
    return lowered.endswith((".local", ".lan", ".home", ".internal", ".arpa"))


def _dns_modules() -> Any | None:
    try:
        import dns.asyncresolver
        import dns.exception
        import dns.resolver
    except Exception:  # noqa: BLE001
        return None
    return dns


async def _resolve_srv(host: str, timeout: float = SRV_LOOKUP_TIMEOUT) -> tuple[str, int] | None:
    """Busca un registro ``_minecraft._tcp.<host>`` (best-effort, nunca lanza)."""
    dns = _dns_modules()
    if dns is None:
        return None
    try:
        answer = await asyncio.wait_for(
            dns.asyncresolver.resolve("_minecraft._tcp." + host, "SRV", lifetime=timeout, search=True),
            timeout=timeout + 0.25,
        )
    except Exception:  # noqa: BLE001 - NXDOMAIN, NoAnswer, timeout, DNS caído...
        return None
    if not getattr(answer, "rrset", None):
        return None
    try:
        record = answer[0]
        target_host = str(record.target).rstrip(".")
        port = int(record.port)
    except Exception:  # noqa: BLE001
        return None
    if not target_host or not (0 < port <= 65535):
        return None
    return target_host, port


async def _resolve_ip(host: str, timeout: float) -> str | None:
    """Valida que ``host`` existe y devuelve una IP (A primero, luego AAAA).

    - ``None`` si dnspython no está disponible o el resolver DNS falla de
      forma transitoria (se dejará que lo intente el sistema al conectar).
    - Lanza :class:`DnsResolutionError` si el dominio definitivamente no
      existe (NXDOMAIN o sin registros A/AAAA), para no esperar timeouts.
    """
    dns = _dns_modules()
    if dns is None:
        return None
    for rtype in ("A", "AAAA"):
        try:
            answer = await asyncio.wait_for(
                dns.asyncresolver.resolve(host, rtype, lifetime=timeout, search=True),
                timeout=timeout + 0.25,
            )
        except dns.resolver.NXDOMAIN as exc:
            raise DnsResolutionError(f"el dominio {host!r} no existe (NXDOMAIN)") from exc
        except dns.resolver.NoAnswer:
            continue  # probamos AAAA
        except Exception:  # noqa: BLE001 - timeout/DNS caído: que resuelva el sistema
            return None
        for record in answer:
            return str(record).rstrip(".")
        return None
    raise DnsResolutionError(f"el dominio {host!r} no tiene registros A/AAAA")


@dataclass(frozen=True)
class ResolvedTarget:
    """Destino TCP real + datos que debe llevar el handshake."""

    connect_host: str
    connect_port: int
    handshake_host: str
    handshake_port: int
    needs_rewrite: bool  # True si el destino TCP no coincide con el nombre del handshake


async def resolve_target(
    target: ServerTarget, *, use_srv: bool = True, timeout: float = 3.0
) -> ResolvedTarget:
    """Calcula el destino TCP (con SRV y DNS si procede) para un objetivo.

    Todo el trabajo DNS comparte un único presupuesto de ``timeout`` segundos
    (como máximo ``DNS_BUDGET``) para no encadenar esperas.
    """
    connect_host, connect_port = target.host, target.port
    needs_rewrite = False
    dns_budget = min(timeout, DNS_BUDGET)
    deadline = time.monotonic() + dns_budget

    if not _is_ip_literal(target.host) and not _is_local_name(target.host):
        # El cliente de Minecraft solo consulta SRV si no se escribió un puerto
        # distinto del de por defecto.
        if use_srv and target.port == DEFAULT_PORT:
            srv = await _resolve_srv(target.host, timeout=max(0.1, dns_budget * 0.5))
            if srv is not None:
                srv_host, srv_port = srv
                remaining = max(0.1, deadline - time.monotonic())
                ip = await _resolve_ip(srv_host, timeout=remaining)
                connect_host, connect_port = ip or srv_host, srv_port
                needs_rewrite = True

        if not needs_rewrite:
            # Validación temprana del dominio: si no existe, error DNS claro y
            # sin quedarse colgado en getaddrinfo. Si existe, dejamos que
            # mcstatus conecte por nombre (misma dirección para conectar y handshake).
            remaining = max(0.1, deadline - time.monotonic())
            await _resolve_ip(target.host, timeout=remaining)

    return ResolvedTarget(
        connect_host=connect_host,
        connect_port=connect_port,
        handshake_host=target.host,
        handshake_port=target.port,
        needs_rewrite=needs_rewrite,
    )


# --------------------------------------------------------------------------- #
# Clasificación de errores
# --------------------------------------------------------------------------- #
def classify_error(exc: BaseException) -> tuple[str, str]:
    """Devuelve ``(tipo, mensaje)`` legible para un fallo de consulta."""
    message = str(exc) or exc.__class__.__name__
    if isinstance(exc, asyncio.TimeoutError) or isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout", "tiempo de espera agotado"
    if type(exc).__name__ in {"LifetimeTimeout", "Timeout"}:
        return "timeout", "tiempo de espera agotado"
    if isinstance(exc, ConnectionRefusedError):
        return "refused", "conexión rechazada (puerto cerrado)"
    if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
        return "reset", "conexión reiniciada por el servidor"
    if isinstance(exc, DnsResolutionError):
        return "dns", str(exc)
    if isinstance(exc, socket.gaierror):
        return "dns", f"no se pudo resolver el dominio: {message}"
    if isinstance(exc, SLPError):
        return "protocol", f"respuesta inválida: {message}"
    text = message.lower()
    if "did not respond with any information" in text:
        # El servidor aceptó la conexión TCP pero la cerró sin contestar al SLP
        # (habitual en servidores con protección anti-bot o firewall delante).
        return "closed", "el servidor cerró la conexión sin responder"
    if any(
        marker in text
        for marker in (
            "nodename nor servname",
            "name or service not known",
            "temporary failure in name resolution",
            "no address associated",
        )
    ):
        return "dns", f"no se pudo resolver el dominio: {message}"
    return "unknown", message


def _should_try_raw_fallback(exc: BaseException) -> bool:
    """¿Merece la pena reintentar con el cliente propio tras fallar mcstatus?

    Solo si el fallo apunta a una respuesta atípica (JSON inválido, paquete
    inesperado...). Nunca ante timeouts, DNS, puerto cerrado o conexión
    reiniciada: reintentar solo gastaría tiempo.
    """
    kind, _ = classify_error(exc)
    if kind in {"timeout", "refused", "dns", "reset", "closed"}:
        return False
    if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
        return False
    return True


# --------------------------------------------------------------------------- #
# Conversión de la respuesta de mcstatus
# --------------------------------------------------------------------------- #
def snapshot_from_mcstatus(status: Any) -> StatusSnapshot:
    """Convierte un ``JavaStatusResponse`` de mcstatus en :class:`StatusSnapshot`."""
    players = status.players
    sample_raw = getattr(players, "sample", None)
    sample: tuple[SamplePlayer, ...] | None = None
    if sample_raw is not None:
        entries = []
        for item in sample_raw:
            name = getattr(item, "name", None)
            uuid = getattr(item, "id", None) or getattr(item, "uuid", None)
            entries.append(
                SamplePlayer(
                    name=name if isinstance(name, str) else "",
                    uuid=uuid if isinstance(uuid, str) and uuid else None,
                )
            )
        sample = sanitize_sample(entries)

    version_name: str | None = None
    version = getattr(status, "version", None)
    if version is not None:
        name = getattr(version, "name", None)
        if isinstance(name, str):
            version_name = name

    motd: str | None = None
    try:
        motd = status.motd.to_plain().strip() or None
    except Exception:  # noqa: BLE001
        motd = None

    latency = getattr(status, "latency", None)
    return StatusSnapshot(
        players_online=max(0, int(players.online)),
        players_max=max(0, int(players.max)),
        sample=sample,
        version_name=version_name,
        motd=motd,
        latency_ms=float(latency) if isinstance(latency, (int, float)) else None,
        source="mcstatus",
    )


# --------------------------------------------------------------------------- #
# Consulta de un servidor
# --------------------------------------------------------------------------- #
async def _probe_with_mcstatus(resolved: ResolvedTarget, timeout: float) -> StatusSnapshot:
    assert JavaServer is not None
    server = JavaServer(resolved.handshake_host, resolved.handshake_port, timeout=timeout)
    status = await server.async_status(tries=1, version=PROTOCOL_VERSION)
    return snapshot_from_mcstatus(status)


async def _probe_with_raw(resolved: ResolvedTarget, timeout: float) -> StatusSnapshot:
    return await raw_status(
        resolved.connect_host,
        resolved.connect_port,
        handshake_host=resolved.handshake_host,
        handshake_port=resolved.handshake_port,
        timeout=timeout,
        protocol_version=PROTOCOL_VERSION,
    )


async def _probe(resolved: ResolvedTarget, *, timeout: float) -> StatusSnapshot:
    """Intenta la consulta con el mejor cliente disponible y devuelve el snapshot."""
    planned_timeout = max(0.2, timeout)
    deadline = time.monotonic() + planned_timeout
    use_mcstatus = HAVE_MCSTATUS and not resolved.needs_rewrite

    if use_mcstatus:
        try:
            return await asyncio.wait_for(
                _probe_with_mcstatus(resolved, planned_timeout), timeout=planned_timeout
            )
        except Exception as exc:  # noqa: BLE001
            remaining = deadline - time.monotonic()
            if remaining > 0.2 and _should_try_raw_fallback(exc):
                return await _probe_with_raw(resolved, remaining)
            raise

    return await _probe_with_raw(resolved, planned_timeout)


async def check_server(
    target: ServerTarget,
    *,
    timeout: float = 5.0,
    use_srv: bool = True,
) -> ScanResult:
    """Consulta un servidor y devuelve siempre un :class:`ScanResult` (nunca lanza).

    ``timeout`` es el presupuesto total para resolución DNS + conexión + respuesta.
    """
    scanned_at = int(time.time())
    connect_host, connect_port = target.host, target.port
    timeout = max(0.2, timeout)
    deadline = time.monotonic() + timeout

    try:
        resolved = await asyncio.wait_for(
            resolve_target(target, use_srv=use_srv, timeout=timeout), timeout=timeout
        )
        connect_host, connect_port = resolved.connect_host, resolved.connect_port
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            raise asyncio.TimeoutError
        snapshot = await _probe(resolved, timeout=remaining)
    except BaseException as exc:  # noqa: BLE001
        kind, message = classify_error(exc)
        return ScanResult(
            target=target,
            online=False,
            scanned_at=scanned_at,
            resolved_host=connect_host,
            resolved_port=connect_port,
            error=message,
            error_kind=kind,
        )

    return ScanResult(
        target=target,
        online=True,
        scanned_at=scanned_at,
        resolved_host=connect_host,
        resolved_port=connect_port,
        status=snapshot,
    )


async def check_servers(
    targets: list[ServerTarget],
    *,
    timeout: float = 5.0,
    concurrency: int = 5,
    use_srv: bool = True,
    on_result: ResultCallback | None = None,
    keep_results: bool = True,
) -> list[ScanResult]:
    """Consulta varios servidores en paralelo respetando ``concurrency``.

    :param on_result: callback opcional ``(resultado, completados, total)``.
    :param keep_results: si es ``False`` no se acumulan los resultados en memoria
        (para recorrer decenas de miles de servidores sin gastar RAM); en ese
        caso devuelve una lista vacía y solo se usa ``on_result``.
    """
    semaphore = asyncio.Semaphore(max(1, concurrency))
    total = len(targets)
    done = 0
    results: list[ScanResult | None] = [None] * total if keep_results else []
    lock = asyncio.Lock()

    async def worker(index: int, target: ServerTarget) -> None:
        nonlocal done
        async with semaphore:
            result = await check_server(target, timeout=timeout, use_srv=use_srv)
        if keep_results:
            results[index] = result
        async with lock:
            done += 1
            current = done
        if on_result is not None:
            try:
                maybe = on_result(result, current, total)
                if asyncio.iscoroutine(maybe):
                    await maybe
            except Exception:  # noqa: BLE001 - la UI nunca debe romper el escaneo
                pass

    if total:
        await asyncio.gather(*(worker(i, t) for i, t in enumerate(targets)))
    if not keep_results:
        return []
    return [r for r in results if r is not None]
