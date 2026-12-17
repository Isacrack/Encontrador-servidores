"""Cliente HTTP(S) mínimo con la biblioteca estándar (sin dependencias externas).

Se usa para descargar los catálogos públicos de servidores (listas de
directorios tipo *minecraft-java-servers* o los ficheros ``servers.json`` de
catálogos alojados en GitHub). En el ejecutable autocontenido (PyInstaller)
conviene evitar dependencias extra y usar solo ``urllib``.

Cualquier fallo de red se traduce en :class:`HttpError` con un mensaje legible
para el usuario; esta capa nunca devuelve contenido corrupto.

Los proxies del sistema se respetan por defecto (``urllib`` lee
``HTTPS_PROXY``/``HTTP_PROXY``); se puede pasar ``proxy=None`` para ignorarlos.
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

ProxyHandler = urllib.request.ProxyHandler

DEFAULT_USER_AGENT = "mctracker (+https://github.com/Isacrack/mctracker)"
#: Tope de tamaño por descarga (8 MB): evita llenar la memoria con respuestas raras.
MAX_BYTES = 8 * 1024 * 1024
#: Variable de entorno para aceptar certificados HTTPS caducados (catálogos caídos).
ENV_INSECURE = "MCTRACKER_TLS_INSECURE"
#: Variable de entorno para NO aceptar certificados caducados (modo estricto).
ENV_STRICT = "MCTRACKER_TLS_STRICT"
_TRUE = {"1", "true", "yes", "sí", "si", "on"}


class InsecureTLSWarning(UserWarning):
    """Aviso: se está aceptando un certificado HTTPS inválido/caducado."""


def insecure_tls_enabled() -> bool:
    """True si ``MCTRACKER_TLS_INSECURE`` pide aceptar certificados caducados."""
    return (os.environ.get(ENV_INSECURE) or "").strip().lower() in _TRUE


def strict_tls_enabled() -> bool:
    """True si ``MCTRACKER_TLS_STRICT`` prohíbe aceptar certificados caducados."""
    return (os.environ.get(ENV_STRICT) or "").strip().lower() in _TRUE


def _ssl_context(insecure: bool = False) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if insecure or insecure_tls_enabled():
        # Algunos directorios tienen el certificado caducado: se puede leer su
        # API aceptando el certificado (solo lectura pública, sin credenciales).
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def is_cert_error(exc: BaseException) -> bool:
    """¿El fallo es un certificado HTTPS caducado/inválido (o verificación TLS)?"""
    text = str(exc).lower()
    return (
        isinstance(exc, ssl.SSLCertVerificationError)
        or "certificate verify failed" in text
        or "certificate_verify_failed" in text
        or "certificate has expired" in text
    )


class HttpError(Exception):
    """Fallo descargando un recurso HTTP (red, HTTP o tamaño)."""


@dataclass(frozen=True)
class HttpResult:
    """Respuesta descargada (cuerpo en bytes y código HTTP)."""

    status: int
    url: str
    body: bytes
    #: True si se descargó aceptando un certificado HTTPS caducado/inválido.
    insecure: bool = False

    def json(self) -> Any:
        """Interpreta el cuerpo como JSON; lanza :class:`HttpError` si no lo es."""
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise HttpError(f"respuesta no JSON de {self.url}: {exc}") from exc


def fetch(
    url: str,
    *,
    timeout: float = 15.0,
    user_agent: str = DEFAULT_USER_AGENT,
    max_bytes: int = MAX_BYTES,
    accept: str = "application/json, text/plain;q=0.9, */*;q=0.5",
    retries: int = 2,
    headers: dict[str, str] | None = None,
    proxy: str | None = "",
    insecure: bool = False,
) -> HttpResult:
    """Descarga ``url`` y devuelve :class:`HttpResult`.

    Reintenta ante errores de red o HTTP 5xx/429 con una espera creciente.
    Lanza :class:`HttpError` si al final no se pudo descargar.

    ``proxy``: vacío (por defecto) = los del entorno del sistema; una URL
    (``http://host:puerto``) = ese proxy; ``None`` = conexión directa.

    Certificados caducados: si la primera conexión falla por certificado se
    reintenta aceptando el certificado **solo** en lecturas públicas sin
    cabeceras propias (``headers``), y la respuesta se marca con
    ``insecure=True`` para que la interfaz lo avise. Con
    ``MCTRACKER_TLS_STRICT=1`` no se acepta nunca; con
    ``MCTRACKER_TLS_INSECURE=1`` (o ``insecure=True``) se acepta desde el
    principio.
    """
    request_headers = {"User-Agent": user_agent, "Accept": accept}
    if headers:
        request_headers.update(headers)

    def build_opener(tls_insecure: bool) -> urllib.request.OpenerDirector:
        handlers: list[Any] = [urllib.request.HTTPSHandler(context=_ssl_context(tls_insecure))]
        if proxy == "":
            pass  # los proxies del entorno (urllib los añade solos)
        elif proxy is None:
            handlers.append(ProxyHandler({}))
        else:
            handlers.append(ProxyHandler({"http": proxy, "https": proxy}))
        return urllib.request.build_opener(*handlers)

    last_error = "error desconocido"
    use_insecure = insecure and not headers
    attempt = 0
    while attempt <= retries:
        request = urllib.request.Request(url, headers=request_headers)
        opener = build_opener(use_insecure)
        try:
            with opener.open(request, timeout=timeout) as response:  # noqa: S310 - URL fija de catálogos
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise HttpError(f"la respuesta de {url} supera {max_bytes} bytes")
                return HttpResult(
                    status=int(response.status or 200), url=url, body=body, insecure=use_insecure
                )
        except HttpError:
            raise
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code} en {url}"
            if exc.code not in (429, 500, 502, 503, 504):
                raise HttpError(last_error) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if is_cert_error(exc) and not use_insecure and not headers and not strict_tls_enabled():
                # Certificado caducado en una lectura pública (sin credenciales):
                # se reintenta aceptándolo (sin gastar reintentos) y la respuesta
                # queda marcada con insecure=True para que la interfaz lo avise.
                use_insecure = True
                continue
            last_error = f"no se pudo conectar con {url}: {exc}"
        if attempt < retries:
            time.sleep(min(8.0, 1.0 * (2**attempt)))
        attempt += 1
    raise HttpError(last_error)
