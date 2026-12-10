"""Conectividade: cada aparelho online e a WAN do roteador."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CHAVE_ROTEADOR
from .coordinator import ConfigOpenWrt, CoordenadorRede
from .entity import EntidadeAparelho


async def async_setup_entry(hass: HomeAssistant, entry: ConfigOpenWrt,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coord = entry.runtime_data
    entidades: list[BinarySensorEntity] = [Online(coord, chave) for chave in coord.aparelhos]
    estado = coord.estado(CHAVE_ROTEADOR)
    if estado is not None and estado.wan is not None:
        entidades.append(Wan(coord))
    async_add_entities(entidades)


class Online(EntidadeAparelho, BinarySensorEntity):
    """Fica disponível mesmo com o aparelho fora: é justamente o que ela informa."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coord: CoordenadorRede, chave: str) -> None:
        super().__init__(coord, chave, "online")

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success or self.chave != CHAVE_ROTEADOR

    @property
    def is_on(self) -> bool:
        return self.coordinator.last_update_success and self.estado is not None


class Wan(EntidadeAparelho, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coord: CoordenadorRede) -> None:
        super().__init__(coord, CHAVE_ROTEADOR, "wan")

    @property
    def is_on(self) -> bool | None:
        e = self.estado
        return bool(e.wan and e.wan.get("conectada")) if e else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        e = self.estado
        if not e or not e.wan:
            return None
        return {"ip": e.wan.get("ip"), "protocolo": e.wan.get("protocolo"), "conectada_ha_s": e.wan.get("uptime_s")}
