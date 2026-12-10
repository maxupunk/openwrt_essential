"""Cria no OpenWrt um usuário rpcd dedicado ao Home Assistant.

A senha do administrador é usada só aqui, em memória, e descartada. O aparelho
passa a ter o usuário ``homeassistant`` com uma senha aleatória (o aparelho
guarda apenas o hash SHA-512) e uma ACL com o mínimo necessário:

* leitura: sistema (CPU, memória, disco, temperatura), interfaces, Wi-Fi
  (iwinfo), leases DHCP, reservas (``uci dhcp``) e a tabela ARP;
* escrita: somente a configuração ``dhcp`` (reservas de IP), e só no roteador.

Por que por SSH: pela API (ubus/rpcd) nem o root pode gravar o arquivo de ACL
nem a configuração ``rpcd`` — o LuCI só libera alguns caminhos. Por isso o
provisionamento roda uma única vez por SSH (com a senha digitada no formulário)
e, daí em diante, o HA usa só o ubus com o usuário dedicado.

O acesso pode ser revogado no próprio aparelho apagando o login do
``/etc/config/rpcd`` e o arquivo de ACL.
"""
from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from .cripto import gerar_sal, gerar_segredo, sha512_crypt

USUARIO_HA = "homeassistant"
GRUPO_ACL = "homeassistant"
ARQUIVO_ACL = "/usr/share/rpcd/acl.d/homeassistant.json"
FIM_HEREDOC = "FIM_ACL_HOMEASSISTANT"

# executa um script sh no aparelho (como administrador); erro → exceção
Executor = Callable[[str], Awaitable[None]]

_SEGURO_ASPAS_SIMPLES = re.compile(r"^[A-Za-z0-9$./_-]+$")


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
            # o rpcd confere o caminho real: /sys/class/thermal/* é link simbólico
            "/sys/class/thermal/thermal_zone0/temp": ["read"],
            "/sys/devices/virtual/thermal/thermal_zone0/temp": ["read"],
        },
    }
    grupo: dict[str, Any] = {
        "description": "Home Assistant (openwrt_essential): leitura da rede e reservas de IP",
        "read": leitura,
    }
    if escrever_dhcp:
        grupo["write"] = {
            "ubus": {"uci": ["add", "set", "delete", "commit", "revert"]},
            "uci": ["dhcp"],
        }
    return {GRUPO_ACL: grupo}


def script_provisionamento(acl: dict[str, Any], hash_senha: str) -> str:
    """Script sh idempotente: grava a ACL, (re)cria o login e recarrega o rpcd."""
    conteudo = json.dumps(acl, indent=1)
    if FIM_HEREDOC in conteudo or not _SEGURO_ASPAS_SIMPLES.match(hash_senha):
        raise ValueError("conteúdo inseguro para o script de provisionamento")
    return "\n".join([
        "set -e",
        f"mkdir -p {ARQUIVO_ACL.rsplit('/', 1)[0]}",
        f"cat > {ARQUIVO_ACL} <<'{FIM_HEREDOC}'",
        conteudo,
        FIM_HEREDOC,
        f"chmod 644 {ARQUIVO_ACL}",
        # remove logins antigos do HA (nomes reais das seções com -X)
        f"for s in $(uci -X show rpcd | sed -n \"s/^rpcd\\.\\([^.]*\\)\\.username='{USUARIO_HA}'$/\\1/p\"); do",
        "  uci delete rpcd.$s",
        "done",
        "s=$(uci add rpcd login)",
        f"uci set rpcd.$s.username='{USUARIO_HA}'",
        f"uci set rpcd.$s.password='{hash_senha}'",
        f"uci add_list rpcd.$s.read='{GRUPO_ACL}'",
        f"uci add_list rpcd.$s.write='{GRUPO_ACL}'",
        "uci commit rpcd",
        "/etc/init.d/rpcd reload",
        "echo OK",
        "",
    ])


async def provisionar(executar: Executor, escrever_dhcp: bool) -> str:
    """Cria/renova o usuário dedicado; devolve a senha gerada (para o HA guardar)."""
    segredo = gerar_segredo()
    await executar(script_provisionamento(montar_acl(escrever_dhcp), sha512_crypt(segredo, gerar_sal())))
    return segredo
