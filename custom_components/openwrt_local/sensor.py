"""Sensores: estado de cada aparelho OpenWrt e sinal Wi-Fi de cada cliente."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfInformation,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api.modelo import Armazenamento, EstadoAparelho
from .const import CHAVE_ROTEADOR
from .coordinator import ConfigOpenWrt, CoordenadorRede
from .entity import EntidadeAparelho, EntidadeCliente, ouvir_novos_clientes


@dataclass(frozen=True, kw_only=True)
class DescricaoAparelho(SensorEntityDescription):
    valor: Callable[[CoordenadorRede, str, EstadoAparelho], Any]
    atributos: Callable[[EstadoAparelho], dict[str, Any]] | None = None
    so_roteador: bool = False


def _pct(a: Armazenamento | None) -> float | None:
    return a.uso_pct if a else None


def _detalhe(a: Armazenamento | None) -> dict[str, Any]:
    return {"total_mb": a.total_mb, "usado_mb": a.usado_mb, "livre_mb": a.livre_mb} if a else {}


def _ligado_desde(e: EstadoAparelho) -> datetime:
    # arredonda ao minuto: o boot não muda entre leituras e o estado não oscila
    return (dt_util.utcnow() - timedelta(seconds=e.uptime_s)).replace(second=0, microsecond=0)


DESCRICOES: tuple[DescricaoAparelho, ...] = (
    DescricaoAparelho(
        key="clientes_wifi", state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement="clientes",
        valor=lambda c, k, e: len({a.mac for a in e.associacoes}),
        atributos=lambda e: {"redes": [{"ssid": r.ssid, "banda": r.banda, "canal": r.canal,
                                        "clientes": sum(1 for a in e.associacoes if a.interface == r.interface)}
                                       for r in e.radios]},
    ),
    DescricaoAparelho(
        key="clientes_rede", state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement="clientes",
        so_roteador=True,
        valor=lambda c, k, e: sum(1 for m in c.conhecidos if c.presente(m)),
    ),
    DescricaoAparelho(
        key="cpu", native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, valor=lambda c, k, e: c.cpu_pct.get(k),
        atributos=lambda e: {"carga_1m": e.carga_1m, "carga_5m": e.carga_5m, "carga_15m": e.carga_15m},
    ),
    DescricaoAparelho(
        key="carga", state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=2,
        entity_registry_enabled_default=False, valor=lambda c, k, e: e.carga_1m,
    ),
    DescricaoAparelho(
        key="memoria", native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, valor=lambda c, k, e: _pct(e.memoria),
        atributos=lambda e: {**_detalhe(e.memoria), "swap": _detalhe(e.swap) or None},
    ),
    DescricaoAparelho(
        key="memoria_livre", device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, entity_registry_enabled_default=False,
        valor=lambda c, k, e: e.memoria.livre_mb if e.memoria else None,
    ),
    DescricaoAparelho(
        key="disco", native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, valor=lambda c, k, e: _pct(e.disco_raiz),
        atributos=lambda e: _detalhe(e.disco_raiz),
    ),
    DescricaoAparelho(
        key="tmp", native_unit_of_measurement=PERCENTAGE, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, entity_category=EntityCategory.DIAGNOSTIC,
        valor=lambda c, k, e: _pct(e.disco_tmp), atributos=lambda e: _detalhe(e.disco_tmp),
    ),
    DescricaoAparelho(
        key="temperatura", device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS, state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0, valor=lambda c, k, e: e.temperatura_c,
    ),
    DescricaoAparelho(
        key="ligado_desde", device_class=SensorDeviceClass.TIMESTAMP, entity_category=EntityCategory.DIAGNOSTIC,
        valor=lambda c, k, e: _ligado_desde(e),
    ),
    DescricaoAparelho(
        key="firmware", entity_category=EntityCategory.DIAGNOSTIC,
        valor=lambda c, k, e: e.versao or None,
        atributos=lambda e: {"descricao": e.firmware, "kernel": e.kernel, "alvo": e.alvo, "modelo": e.modelo},
    ),
    DescricaoAparelho(
        key="ip_wan", entity_category=EntityCategory.DIAGNOSTIC, so_roteador=True,
        valor=lambda c, k, e: (e.wan or {}).get("ip"),
        atributos=lambda e: {"protocolo": (e.wan or {}).get("protocolo")},
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigOpenWrt,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coord = entry.runtime_data
    entidades: list[SensorEntity] = []
    for chave in coord.aparelhos:
        estado = coord.estado(chave)
        for d in DESCRICOES:
            if d.so_roteador and chave != CHAVE_ROTEADOR:
                continue
            if d.key == "temperatura" and estado is not None and estado.temperatura_c is None:
                continue  # aparelho sem sensor de temperatura
            entidades.append(SensorAparelho(coord, chave, d))
    async_add_entities(entidades)
    ouvir_novos_clientes(entry, async_add_entities, lambda c, mac: [SinalCliente(c, mac)])


class SensorAparelho(EntidadeAparelho, SensorEntity):
    entity_description: DescricaoAparelho

    def __init__(self, coord: CoordenadorRede, chave: str, descricao: DescricaoAparelho) -> None:
        super().__init__(coord, chave, descricao.key)
        self.entity_description = descricao

    @property
    def native_value(self) -> Any:
        e = self.estado
        return self.entity_description.valor(self.coordinator, self.chave, e) if e else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        e, f = self.estado, self.entity_description.atributos
        return f(e) if e and f else None


class SinalCliente(EntidadeCliente, SensorEntity):
    """Sinal Wi-Fi do cliente no AP em que está associado (dBm)."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coord: CoordenadorRede, mac: str) -> None:
        super().__init__(coord, mac, "sinal")

    @property
    def available(self) -> bool:
        c = self.cliente
        return super().available and c is not None and c.via == "wifi"

    @property
    def native_value(self) -> int | None:
        c = self.cliente
        return c.sinal_dbm if c else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        c = self.cliente
        if c is None or c.via != "wifi":
            return None
        return {"qualidade_pct": c.qualidade, "ponto_de_acesso": c.ap_nome, "ssid": c.ssid, "banda": c.banda,
                "taxa_rx_mbps": c.taxa_rx_mbps, "taxa_tx_mbps": c.taxa_tx_mbps}
