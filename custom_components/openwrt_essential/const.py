"""Constantes da integração OpenWrt Essential."""
from __future__ import annotations

from datetime import timedelta

DOMAIN = "openwrt_essential"
TITULO = "OpenWrt Essential"

# dados da entrada / subentrada
CONF_HOST = "host"
CONF_URL = "url"
CONF_USUARIO = "usuario"
CONF_SEGREDO = "segredo"  # senha gerada do usuário dedicado (nunca a do admin)
CONF_SENHA_ADMIN = "senha"  # só no formulário; jamais persistida

SUBENTRADA_AP = "ponto_de_acesso"
CHAVE_ROTEADOR = "roteador"

# opções
OPT_AUSENCIA_S = "considerar_ausente_s"
OPT_RASTREAR_NOVOS = "rastrear_novos"
OPT_INTERVALO_S = "intervalo_s"
PADRAO_AUSENCIA_S = 180
PADRAO_INTERVALO_S = 30
PADRAO_RASTREAR_NOVOS = True

INTERVALO_MIN = timedelta(seconds=10)
SINAL_NOVOS_CLIENTES = f"{DOMAIN}_novos_clientes_{{}}"

SERVICO_RESERVAR = "reservar_ip"
SERVICO_REMOVER = "remover_reserva"
