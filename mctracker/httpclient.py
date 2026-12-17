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
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

ProxyHandler = urllib.request.ProxyHandler

DEFAULT_USER_AGENT = "mctracker (+https://github.com/Isacrack/mctracker)"
#: Tope de tamaño por descarga (8 MB): evita llenar la memoria con respuestas raras.
MAX_BYTES = 8 * 1024 * 1024


class HttpError(Exception):
    """Fallo descargando un recurso HTTP (red, HTTP o tamaño)."""


@dataclass(frozen=True)
class HttpResult:
    """Respuesta descargada (cuerpo en bytes y código HTTP)."""

    status: int
    url: str
    body: bytes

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
) -> HttpResult:
    """Descarga ``url`` y devuelve :class:`HttpResult`.

    Reintenta ante errores de red o HTTP 5xx/429 con una espera creciente.
    Lanza :class:`HttpError` si al final no se pudo descargar.

    ``proxy``: vacío (por defecto) = los del entorno del sistema; una URL
    (``http://host:puerto``) = ese proxy; ``None`` = conexión directa.
    """
    request_headers = {"User-Agent": user_agent, "Accept": accept}
    if headers:
        request_headers.update(headers)

    if proxy == "":
        opener = urllib.request.build_opener()
    elif proxy is None:
        opener = urllib.request.build_opener(ProxyHandler({}))
    else:
        opener = urllib.request.build_opener(ProxyHandler({"http": proxy, "https": proxy}))

    last_error = "error desconocido"
    for attempt in range(retries + 1):
        request = urllib.request.Request(url, headers=request_headers)
        try:
            with opener.open(request, timeout=timeout) as response:  # noqa: S310 - URL fija de catálogos
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise HttpError(f"la respuesta de {url} supera {max_bytes} bytes")
                return HttpResult(status=int(response.status or 200), url=url, body=body)
        except HttpError:
            raise
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code} en {url}"
            if exc.code not in (429, 500, 502, 503, 504):
                raise HttpError(last_error) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = f"no se pudo conectar con {url}: {exc}"
        if attempt < retries:
            time.sleep(min(8.0, 1.0 * (2**attempt)))
    raise HttpError(last_error)
