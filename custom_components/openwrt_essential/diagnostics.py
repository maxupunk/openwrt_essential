"""Diagnóstico para suporte: sem segredos e sem MACs completos."""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_SEGREDO
from .coordinator import ConfigOpenWrt

OCULTAR = {CONF_SEGREDO, "ip", "ip_wan", "segredo"}


def _mac_parcial(mac: str) -> str:
    return mac[:8] + ":xx:xx:xx"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigOpenWrt) -> dict[str, Any]:
    coord = entry.runtime_data
    rede = coord.data
    return {
        "entrada": async_redact_data(dict(entry.data), OCULTAR),
        "opcoes": dict(entry.options),
        "pontos_de_acesso": [
            {"titulo": s.title, "dados": async_redact_data(dict(s.data), OCULTAR)} for s in entry.subentries.values()
        ],
        "aparelhos": {
            chave: {
                "online": chave in (rede.aparelhos if rede else {}),
                "estado": async_redact_data(
                    {k: v for k, v in asdict(rede.aparelhos[chave]).items()
                     if k not in ("associacoes", "leases", "reservas", "arp_ativos")}, OCULTAR)
                if rede and chave in rede.aparelhos else None,
                "associacoes": len(rede.aparelhos[chave].associacoes) if rede and chave in rede.aparelhos else 0,
            }
            for chave in coord.aparelhos
        },
        "clientes": {
            _mac_parcial(m): {"via": c.via, "conectado": c.conectado, "banda": c.banda, "sinal_dbm": c.sinal_dbm,
                              "ip_fixo": c.ip_fixo}
            for m, c in (rede.clientes.items() if rede else [])
        },
        "conhecidos": len(coord.conhecidos),
    }
