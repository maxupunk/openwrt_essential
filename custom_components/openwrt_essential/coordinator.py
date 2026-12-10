"""Coordenador: lê todos os aparelhos da rede e mantém a presença dos clientes."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import conexao
from .api.modelo import Cliente, ContadoresCpu, EstadoAparelho, EstadoRede, consolidar, uso_cpu_pct
from .api.openwrt import AparelhoOpenWrt
from .api.ubus import ErroAutenticacao, ErroConexao, ErroPermissao, ErroUbus
from .const import (
    CHAVE_ROTEADOR,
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
VERSAO_STORE = 1
SALVAR_ATRASO_S = 60


@dataclass
class ClienteConhecido:
    mac: str
    nome: str
    wifi: bool  # já foi visto no Wi-Fi (ARP não conta como presença)
    visto: datetime | None


ConfigOpenWrt = ConfigEntry["CoordenadorRede"]


class CoordenadorRede(DataUpdateCoordinator[EstadoRede]):
    """Uma entrada = uma rede: o roteador (DHCP) e os pontos de acesso (subentradas)."""

    config_entry: ConfigOpenWrt

    def __init__(self, hass: HomeAssistant, entry: ConfigOpenWrt) -> None:
        intervalo = int(entry.options.get(OPT_INTERVALO_S, PADRAO_INTERVALO_S))
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} {entry.title}",
                         update_interval=timedelta(seconds=intervalo))
        self.aparelhos: dict[str, AparelhoOpenWrt] = {CHAVE_ROTEADOR: conexao.aparelho(hass, dict(entry.data))}
        self.nomes_subentradas: dict[str, str] = {}
        self.id_dispositivo_roteador: str | None = None  # preenchido no setup, antes das plataformas
        for sub in entry.subentries.values():
            if sub.subentry_type == SUBENTRADA_AP:
                self.aparelhos[sub.subentry_id] = conexao.aparelho(hass, dict(sub.data))
                self.nomes_subentradas[sub.subentry_id] = sub.title
        self.urls: dict[str, str] = {CHAVE_ROTEADOR: entry.data["url"]}
        self.urls.update({s.subentry_id: s.data["url"] for s in entry.subentries.values()})
        self.conhecidos: dict[str, ClienteConhecido] = {}
        self.cpu_pct: dict[str, float | None] = {}
        self._cpu_anterior: dict[str, ContadoresCpu | None] = {}
        self._store: Store = Store(hass, VERSAO_STORE, f"{DOMAIN}.{entry.entry_id}")
        self._ultimo_salvo = dt_util.utcnow()

    # ------------------------------------------------------------------
    # opções
    # ------------------------------------------------------------------
    @property
    def ausencia(self) -> timedelta:
        return timedelta(seconds=int(self.config_entry.options.get(OPT_AUSENCIA_S, PADRAO_AUSENCIA_S)))

    @property
    def rastrear_novos(self) -> bool:
        return bool(self.config_entry.options.get(OPT_RASTREAR_NOVOS, PADRAO_RASTREAR_NOVOS))

    # ------------------------------------------------------------------
    # persistência dos clientes conhecidos (entidades sobrevivem a reinícios)
    # ------------------------------------------------------------------
    async def async_carregar(self) -> None:
        dados = await self._store.async_load() or {}
        for mac, c in (dados.get("clientes") or {}).items():
            visto = dt_util.parse_datetime(c["visto"]) if c.get("visto") else None
            self.conhecidos[mac] = ClienteConhecido(mac, c.get("nome", ""), bool(c.get("wifi")), visto)

    def _dados_store(self) -> dict:
        return {"clientes": {
            m: {"nome": c.nome, "wifi": c.wifi, "visto": c.visto.isoformat() if c.visto else None}
            for m, c in self.conhecidos.items()
        }}

    def esquecer(self, mac: str) -> None:
        self.conhecidos.pop(mac, None)
        self._store.async_delay_save(self._dados_store, SALVAR_ATRASO_S)

    # ------------------------------------------------------------------
    # atualização
    # ------------------------------------------------------------------
    async def _async_update_data(self) -> EstadoRede:
        chaves = list(self.aparelhos)
        resultados = await asyncio.gather(
            *(self.aparelhos[k].ler_estado(incluir_dhcp=(k == CHAVE_ROTEADOR)) for k in chaves),
            return_exceptions=True,
        )
        estados: dict[str, EstadoAparelho | None] = {}
        for chave, r in zip(chaves, resultados):
            estados[chave] = self._tratar(chave, r)

        so_wifi = {m for m, c in self.conhecidos.items() if c.wifi}
        rede = consolidar(estados, so_wifi)
        self._calcular_cpu(rede)
        self._registrar_presenca(rede)
        return rede

    def _tratar(self, chave: str, r: EstadoAparelho | BaseException) -> EstadoAparelho | None:
        roteador = chave == CHAVE_ROTEADOR
        id_problema = f"reautenticar_{chave}"
        if isinstance(r, (ErroAutenticacao, ErroPermissao)):
            if roteador:
                raise ConfigEntryAuthFailed(str(r)) from r
            ir.async_create_issue(
                self.hass, DOMAIN, id_problema, is_fixable=False, severity=ir.IssueSeverity.ERROR,
                translation_key="ap_sem_acesso",
                translation_placeholders={"ap": self.nomes_subentradas.get(chave, chave)},
            )
            return None
        if isinstance(r, (ErroConexao, ErroUbus)):
            if roteador:
                raise UpdateFailed(f"roteador inacessível: {r}") from r
            _LOGGER.debug("Ponto de acesso %s inacessível: %s", chave, r)
            return None
        if isinstance(r, BaseException):
            raise r
        if not roteador:
            ir.async_delete_issue(self.hass, DOMAIN, id_problema)
        return r

    def _calcular_cpu(self, rede: EstadoRede) -> None:
        for chave in self.aparelhos:
            estado = rede.aparelhos.get(chave)
            atual = estado.cpu if estado else None
            self.cpu_pct[chave] = uso_cpu_pct(self._cpu_anterior.get(chave), atual)
            self._cpu_anterior[chave] = atual

    def _registrar_presenca(self, rede: EstadoRede) -> None:
        agora = dt_util.utcnow()
        mudou = False
        for mac, c in rede.clientes.items():
            k = self.conhecidos.get(mac)
            if k is None:
                if not (c.conectado and self.rastrear_novos):
                    continue
                k = self.conhecidos[mac] = ClienteConhecido(mac, c.nome, False, None)
                mudou = True
            if c.nome and c.nome != k.nome:
                k.nome, mudou = c.nome, True
            if c.via == "wifi" and not k.wifi:
                k.wifi, mudou = True, True
            if c.conectado:
                k.visto = agora
        # async_delay_save reagenda a cada chamada: só chama quando há o que salvar,
        # e os horários de "visto" no máximo a cada 10 min (e no desligamento)
        if mudou or agora - self._ultimo_salvo >= timedelta(minutes=10):
            self._ultimo_salvo = agora
            self._store.async_delay_save(self._dados_store, SALVAR_ATRASO_S)

    # ------------------------------------------------------------------
    # consultas para as entidades
    # ------------------------------------------------------------------
    def presente(self, mac: str) -> bool:
        k = self.conhecidos.get(mac)
        return bool(k and k.visto and dt_util.utcnow() - k.visto <= self.ausencia)

    def cliente(self, mac: str) -> Cliente | None:
        return self.data.clientes.get(mac) if self.data else None

    def estado(self, chave: str) -> EstadoAparelho | None:
        return self.data.aparelhos.get(chave) if self.data else None

    @property
    def roteador_online(self) -> bool:
        return self.estado(CHAVE_ROTEADOR) is not None

    # ------------------------------------------------------------------
    # comandos
    # ------------------------------------------------------------------
    async def reservar_ip(self, mac: str, ip: str, nome: str) -> None:
        await self.aparelhos[CHAVE_ROTEADOR].reservar_ip(mac, ip, nome)
        await self.async_request_refresh()

    async def remover_reserva(self, mac: str) -> None:
        await self.aparelhos[CHAVE_ROTEADOR].remover_reserva(mac)
        await self.async_request_refresh()
