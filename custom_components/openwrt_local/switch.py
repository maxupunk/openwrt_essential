"""Chave "IP fixo" de cada cliente: cria ou remove a reserva DHCP no roteador."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api.ubus import ErroUbus
from .coordinator import ConfigOpenWrt, CoordenadorRede
from .entity import EntidadeCliente, ouvir_novos_clientes


async def async_setup_entry(hass: HomeAssistant, entry: ConfigOpenWrt,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    ouvir_novos_clientes(entry, async_add_entities, lambda c, mac: [IpFixo(c, mac)])


class IpFixo(EntidadeCliente, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coord: CoordenadorRede, mac: str) -> None:
        super().__init__(coord, mac, "ip_fixo")

    @property
    def available(self) -> bool:
        c = self.cliente
        # para fixar é preciso conhecer o IP (lease, ARP ou reserva existente)
        return super().available and self.coordinator.roteador_online and c is not None and bool(c.ip)

    @property
    def is_on(self) -> bool | None:
        c = self.cliente
        return c.ip_fixo if c else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        c = self.cliente
        if c is None:
            return None
        return {"ip": c.reserva.ip if c.reserva else c.ip, "nome_dns": c.reserva.nome if c.reserva else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        c = self.cliente
        if c is None or not c.ip:
            raise HomeAssistantError(f"IP de {self.mac} desconhecido")
        try:
            await self.coordinator.reservar_ip(self.mac, c.ip, c.nome or self.mac)
        except ErroUbus as err:
            raise HomeAssistantError(str(err)) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        try:
            await self.coordinator.remover_reserva(self.mac)
        except ErroUbus as err:
            raise HomeAssistantError(str(err)) from err
