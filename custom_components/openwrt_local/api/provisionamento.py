"""Cria no OpenWrt um usuário rpcd dedicado ao Home Assistant.

A senha do administrador é usada só aqui, em memória, e descartada. O aparelho
passa a ter o usuário ``homeassistant`` com uma senha aleatória (o aparelho
guarda apenas o hash SHA-512) e uma ACL com o mínimo necessário:

* leitura: sistema (CPU, memória, disco, temperatura), interfaces, Wi-Fi
  (iwinfo), leases DHCP, reservas (``uci dhcp``) e a tabela ARP;
* escrita: somente a configuração ``dhcp`` (reservas de IP), e só no roteador.

O acesso pode ser revogado no próprio aparelho apagando o login do
``/etc/config/rpcd`` e o arquivo de ACL.
"""
from __future__ import annotations

import json
from typing import Any

from .cripto import gerar_sal, gerar_segredo, sha512_crypt
from .ubus import ClienteUbus, ErroUbus

USUARIO_HA = "homeassistant"
GRUPO_ACL = "homeassistant"
ARQUIVO_ACL = "/usr/share/rpcd/acl.d/homeassistant.json"


def montar_acl(escrever_dhcp: bool) -> dict[str, Any]:
    leitura = {
        "ubus": {
            "system": ["board", "info"],
            "network.interface": ["dump"],
            "iwinfo": ["devices", "info", "assoclist"],
            "luci-rpc": ["getDHCPLeases", "getHostHints"],
            "uci": ["get", "changes"],
            "file": ["read"],
            "session": ["access", "login"],
        },
        "uci": ["dhcp", "wireless", "system"],
        "file": {
            "/proc/net/arp": ["read"],
            "/proc/stat": ["read"],
            "/sys/class/thermal/thermal_zone0/temp": ["read"],
        },
    }
    grupo: dict[str, Any] = {
        "description": "Home Assistant (openwrt_local): leitura da rede e reservas de IP",
        "read": leitura,
    }
    if escrever_dhcp:
        grupo["write"] = {
            "ubus": {"uci": ["add", "set", "delete", "commit", "revert"]},
            "uci": ["dhcp"],
        }
    return {GRUPO_ACL: grupo}


async def provisionar(admin: ClienteUbus, escrever_dhcp: bool) -> str:
    """Cria/renova o usuário dedicado; devolve a senha gerada (para o HA guardar)."""
    segredo = gerar_segredo()
    hash_senha = sha512_crypt(segredo, gerar_sal())

    await admin.chamar("file", "write", {
        "path": ARQUIVO_ACL,
        "data": json.dumps(montar_acl(escrever_dhcp), indent=1),
        "mode": 0o644,
    })

    logins = (await admin.chamar("uci", "get", {"config": "rpcd", "type": "login"}, opcional=True)).get("values") or {}
    valores = {"username": USUARIO_HA, "password": hash_senha, "read": [GRUPO_ACL], "write": [GRUPO_ACL]}
    existentes = [s for s, v in logins.items() if v.get("username") == USUARIO_HA]
    if existentes:
        await admin.chamar("uci", "set", {"config": "rpcd", "section": existentes[0], "values": valores})
        for extra in existentes[1:]:
            await admin.chamar("uci", "delete", {"config": "rpcd", "section": extra})
    else:
        await admin.chamar("uci", "add", {"config": "rpcd", "type": "login", "values": valores})
    await admin.chamar("uci", "commit", {"config": "rpcd"})

    # o rpcd só lê arquivos de ACL ao (re)iniciar
    try:
        await admin.chamar("rc", "init", {"name": "rpcd", "action": "reload"})
    except ErroUbus:
        pass  # alguns builds não têm o objeto rc; o teste de login abaixo decide
    return segredo
