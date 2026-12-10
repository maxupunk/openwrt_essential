"""Fábrica de conexões: um só lugar sabe montar transporte + cliente + fachada."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api.openwrt import AparelhoOpenWrt
from .api.ubus import SESSAO_ANONIMA, ClienteUbus, ErroConexao, transporte_aiohttp
from .const import CONF_SEGREDO, CONF_URL, CONF_USUARIO


def _sessao_http(hass: HomeAssistant):
    # certificados autoassinados são a regra no OpenWrt: não verificamos SSL
    return async_get_clientsession(hass, verify_ssl=False)


def cliente(hass: HomeAssistant, url: str, usuario: str, senha: str) -> ClienteUbus:
    return ClienteUbus(transporte_aiohttp(_sessao_http(hass), f"{url}/ubus"), usuario, senha)


def aparelho(hass: HomeAssistant, dados: dict[str, Any]) -> AparelhoOpenWrt:
    return AparelhoOpenWrt(cliente(hass, dados[CONF_URL], dados[CONF_USUARIO], dados[CONF_SEGREDO]))


async def detectar_url(hass: HomeAssistant, host: str) -> str:
    """Prefere HTTPS (a senha não trafega em claro); cai para HTTP."""
    host = host.strip().rstrip("/")
    if "://" in host:
        candidatos = [host]
    else:
        candidatos = [f"https://{host}", f"http://{host}"]
    ultimo: Exception | None = None
    for url in candidatos:
        t = transporte_aiohttp(_sessao_http(hass), f"{url}/ubus", tempo_limite=5)
        try:
            r = await t({"jsonrpc": "2.0", "id": 1, "method": "call",
                         "params": [SESSAO_ANONIMA, "session", "access", {}]})
        except Exception as err:  # noqa: BLE001
            ultimo = err
            continue
        if isinstance(r, dict) and ("result" in r or "error" in r):
            return url
    raise ErroConexao(f"nenhum ubus respondeu em {host}: {ultimo}")
