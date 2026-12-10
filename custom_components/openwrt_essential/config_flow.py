"""Configuração pela interface.

A senha do administrador só existe dentro do fluxo: é usada para criar o
usuário dedicado ``homeassistant`` no aparelho e descartada. A entrada guarda
apenas a senha aleatória desse usuário (que só lê a rede e, no roteador, só
altera reservas de IP).
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from . import conexao
from .api.provisionamento import USUARIO_HA, provisionar
from .api.ssh import SshIndisponivel, SshSenhaRecusada, executor_ssh
from .api.ubus import SESSAO_ANONIMA, ErroAutenticacao, ErroConexao, ErroPermissao, ErroUbus, transporte_aiohttp
from .const import (
    CHAVE_ROTEADOR,
    CONF_HOST,
    CONF_SEGREDO,
    CONF_SENHA_ADMIN,
    CONF_URL,
    CONF_USUARIO,
    DOMAIN,
    OPT_AUSENCIA_S,
    OPT_INTERVALO_S,
    OPT_RASTREAR_NOVOS,
    PADRAO_AUSENCIA_S,
    PADRAO_INTERVALO_S,
    PADRAO_RASTREAR_NOVOS,
    SUBENTRADA_AP,
)

_LOGGER = logging.getLogger(__name__)
TENTATIVAS_NOVO_LOGIN = 5


class FalhaFluxo(Exception):
    """Erro já traduzido para a chave de erro do formulário."""

    def __init__(self, chave: str) -> None:
        super().__init__(chave)
        self.chave = chave


async def provisionar_aparelho(hass: HomeAssistant, host: str, usuario: str, senha: str,
                               escrever_dhcp: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fluxo comum: conecta como admin, cria o usuário dedicado e confere o acesso.

    Devolve (dados para persistir, placa do aparelho). A senha do admin não sai daqui.
    """
    try:
        url = await conexao.detectar_url(hass, host)
        # 1) confere a senha pelo ubus (mensagem de erro clara e dados da placa)
        admin = conexao.cliente(hass, url, usuario, senha)
        await admin.entrar()
        placa = await admin.chamar("system", "board")
        # 2) cria o acesso dedicado por SSH, uma única vez (a API não permite)
        segredo = await provisionar(executor_ssh(_host_id(host), usuario, senha), escrever_dhcp)
    except SshSenhaRecusada as err:
        raise FalhaFluxo("ssh_senha_recusada") from err
    except SshIndisponivel as err:
        _LOGGER.warning("SSH indisponível em %s: %s", host, err)
        raise FalhaFluxo("ssh_indisponivel") from err
    except ErroAutenticacao as err:
        raise FalhaFluxo("invalid_auth") from err
    except ErroPermissao as err:
        raise FalhaFluxo("sem_permissao_admin") from err
    except ErroConexao as err:
        raise FalhaFluxo("cannot_connect") from err
    except ErroUbus as err:
        _LOGGER.warning("Falha ao preparar o acesso em %s: %s", host, err)
        raise FalhaFluxo("falha_provisionamento") from err

    dados = {CONF_HOST: host.strip(), CONF_URL: url, CONF_USUARIO: USUARIO_HA, CONF_SEGREDO: segredo}
    # o rpcd recarrega as ACLs em segundo plano: confere o novo acesso com paciência
    ultimo: Exception | None = None
    for tentativa in range(TENTATIVAS_NOVO_LOGIN):
        try:
            novo = conexao.aparelho(hass, dados)
            await novo.placa()
            return dados, placa
        except ErroUbus as err:
            ultimo = err
            await asyncio.sleep(1 + tentativa)
    _LOGGER.warning("Usuário dedicado criado em %s, mas o acesso falhou: %s", host, ultimo)
    raise FalhaFluxo("falha_provisionamento")


def _schema_credenciais(host: str | None = None, usuario: str = "root", com_host: bool = True) -> vol.Schema:
    campos: dict[Any, Any] = {}
    if com_host:
        campos[vol.Required(CONF_HOST, default=host or vol.UNDEFINED)] = selector.TextSelector()
    campos[vol.Required(CONF_USUARIO, default=usuario)] = selector.TextSelector()
    campos[vol.Required(CONF_SENHA_ADMIN)] = selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )
    return vol.Schema(campos)


def _titulo(placa: dict[str, Any], host: str) -> str:
    return placa.get("hostname") or host


class OpenWrtConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        erros: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            # sem raise_on_progress: um formulário abandonado não bloqueia uma nova tentativa
            await self.async_set_unique_id(_host_id(host), raise_on_progress=False)
            self._abort_if_unique_id_configured()
            try:
                dados, placa = await provisionar_aparelho(
                    self.hass, host, user_input[CONF_USUARIO], user_input[CONF_SENHA_ADMIN], escrever_dhcp=True
                )
            except FalhaFluxo as f:
                erros["base"] = f.chave
            else:
                return self.async_create_entry(title=_titulo(placa, host), data=dados)
        return self.async_show_form(
            step_id="user",
            # devolve host/usuário digitados, nunca a senha
            data_schema=self.add_suggested_values_to_schema(
                _schema_credenciais(), {k: v for k, v in (user_input or {}).items() if k != CONF_SENHA_ADMIN}
            ),
            errors=erros,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entrada = self._get_reauth_entry()
        erros: dict[str, str] = {}
        if user_input is not None:
            try:
                dados, _ = await provisionar_aparelho(
                    self.hass, entrada.data[CONF_HOST], user_input[CONF_USUARIO], user_input[CONF_SENHA_ADMIN],
                    escrever_dhcp=True,
                )
            except FalhaFluxo as f:
                erros["base"] = f.chave
            else:
                return self.async_update_reload_and_abort(entrada, data=dados)
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=_schema_credenciais(com_host=False), errors=erros,
            description_placeholders={"host": entrada.data[CONF_HOST]},
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entrada = self._get_reconfigure_entry()
        erros: dict[str, str] = {}
        if user_input is not None:
            try:
                dados, _ = await provisionar_aparelho(
                    self.hass, user_input[CONF_HOST], user_input[CONF_USUARIO], user_input[CONF_SENHA_ADMIN],
                    escrever_dhcp=True,
                )
            except FalhaFluxo as f:
                erros["base"] = f.chave
            else:
                return self.async_update_reload_and_abort(entrada, data=dados, unique_id=_host_id(dados[CONF_HOST]))
        return self.async_show_form(
            step_id="reconfigure", data_schema=_schema_credenciais(host=entrada.data[CONF_HOST]), errors=erros,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return OpcoesOpenWrt()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRADA_AP: PontoDeAcessoFlow}


def _host_id(host: str) -> str:
    h = host.strip().lower()
    return (urlparse(h).hostname if "://" in h else h.split("/")[0]) or h


class PontoDeAcessoFlow(ConfigSubentryFlow):
    """Adiciona/reconfigura um ponto de acesso OpenWrt (só leitura)."""

    async def _sugestoes(self) -> list[selector.SelectOptionDict]:
        """Aparelhos da LAN que respondem ao ubus e ainda não foram adicionados."""
        entrada = self._get_entry()
        coord = getattr(entrada, "runtime_data", None)
        if coord is None or coord.data is None:
            return []
        usados = {_host_id(entrada.data[CONF_HOST])} | {_host_id(s.data[CONF_HOST]) for s in entrada.subentries.values()}
        candidatos = {c.ip: c.nome for c in coord.data.clientes.values() if c.ip and c.ip not in usados}

        async def responde(ip: str) -> bool:
            t = transporte_aiohttp(conexao._sessao_http(self.hass), f"http://{ip}/ubus", tempo_limite=2)
            try:
                r = await t({"jsonrpc": "2.0", "id": 1, "method": "call",
                             "params": [SESSAO_ANONIMA, "session", "access", {}]})
                return isinstance(r, dict) and "result" in r
            except Exception:  # noqa: BLE001
                return False

        ips = list(candidatos)
        respostas = await asyncio.gather(*(responde(ip) for ip in ips))
        return [selector.SelectOptionDict(value=ip, label=f"{ip} — {candidatos[ip] or 'OpenWrt'}")
                for ip, ok in zip(ips, respostas) if ok]

    async def _formulario(self, step_id: str, erros: dict[str, str], host: str | None = None) -> SubentryFlowResult:
        sugestoes = await self._sugestoes()
        campo_host: Any = (
            selector.SelectSelector(selector.SelectSelectorConfig(options=sugestoes, custom_value=True, mode="dropdown"))
            if sugestoes else selector.TextSelector()
        )
        schema = vol.Schema({
            vol.Required(CONF_HOST, default=host or (sugestoes[0]["value"] if sugestoes else vol.UNDEFINED)): campo_host,
            vol.Required(CONF_USUARIO, default="root"): selector.TextSelector(),
            vol.Required(CONF_SENHA_ADMIN): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        })
        return self.async_show_form(step_id=step_id, data_schema=schema, errors=erros,
                                    description_placeholders={"encontrados": str(len(sugestoes))})

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        erros: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            entrada = self._get_entry()
            if any(_host_id(s.data[CONF_HOST]) == _host_id(host) for s in entrada.subentries.values()) \
                    or _host_id(entrada.data[CONF_HOST]) == _host_id(host):
                return self.async_abort(reason="already_configured")
            try:
                dados, placa = await provisionar_aparelho(
                    self.hass, host, user_input[CONF_USUARIO], user_input[CONF_SENHA_ADMIN], escrever_dhcp=False
                )
            except FalhaFluxo as f:
                erros["base"] = f.chave
            else:
                return self.async_create_entry(title=_titulo(placa, host), data=dados, unique_id=_host_id(host))
        return await self._formulario("user", erros)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        erros: dict[str, str] = {}
        if user_input is not None:
            try:
                dados, placa = await provisionar_aparelho(
                    self.hass, user_input[CONF_HOST], user_input[CONF_USUARIO], user_input[CONF_SENHA_ADMIN],
                    escrever_dhcp=False,
                )
            except FalhaFluxo as f:
                erros["base"] = f.chave
            else:
                return self.async_update_and_abort(self._get_entry(), sub, data=dados,
                                                   title=_titulo(placa, dados[CONF_HOST]))
        return await self._formulario("reconfigure", erros, host=sub.data[CONF_HOST])


class OpcoesOpenWrt(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={
                OPT_AUSENCIA_S: int(user_input[OPT_AUSENCIA_S]),
                OPT_INTERVALO_S: int(user_input[OPT_INTERVALO_S]),
                OPT_RASTREAR_NOVOS: bool(user_input[OPT_RASTREAR_NOVOS]),
            })
        o = self.config_entry.options
        schema = vol.Schema({
            vol.Required(OPT_AUSENCIA_S, default=o.get(OPT_AUSENCIA_S, PADRAO_AUSENCIA_S)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=30, max=1800, step=10, mode="box", unit_of_measurement="s")),
            vol.Required(OPT_INTERVALO_S, default=o.get(OPT_INTERVALO_S, PADRAO_INTERVALO_S)): selector.NumberSelector(
                selector.NumberSelectorConfig(min=10, max=300, step=5, mode="box", unit_of_measurement="s")),
            vol.Required(OPT_RASTREAR_NOVOS, default=o.get(OPT_RASTREAR_NOVOS, PADRAO_RASTREAR_NOVOS)):
                selector.BooleanSelector(),
        })
        return self.async_show_form(step_id="init", data_schema=schema)


__all__ = ["CHAVE_ROTEADOR", "OpenWrtConfigFlow", "provisionar_aparelho"]
