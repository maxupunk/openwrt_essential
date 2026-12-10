"""Presença dos clientes (Wi-Fi em qualquer AP, ou cabo pelo ARP do roteador)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import ScannerEntity, SourceType
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ConfigOpenWrt, CoordenadorRede
from .entity import EntidadeCliente, ouvir_novos_clientes


async def async_setup_entry(hass: HomeAssistant, entry: ConfigOpenWrt,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    ouvir_novos_clientes(entry, async_add_entities, lambda c, mac: [Presenca(c, mac)])


class Presenca(EntidadeCliente, ScannerEntity):
    _attr_name = None  # usa o nome do dispositivo

    def __init__(self, coord: CoordenadorRede, mac: str) -> None:
        super().__init__(coord, mac, None)

    # O ScannerEntity só se liga a um dispositivo que já exista com o MAC; aqui o
    # dispositivo do cliente é nosso (as plataformas sobem em paralelo), então o
    # rastreador declara o mesmo DeviceInfo das outras entidades do cliente.
    @property
    def device_info(self) -> DeviceInfo | None:
        return self._attr_device_info

    @property
    def unique_id(self) -> str | None:
        return self._attr_unique_id

    # O ScannerEntity desativa o rastreador quando o MAC não casa com um
    # dispositivo já existente; aqui a presença é o objetivo da integração.
    @property
    def entity_registry_enabled_default(self) -> bool:
        return True

    @property
    def source_type(self) -> SourceType:
        return SourceType.ROUTER

    @property
    def is_connected(self) -> bool:
        return self.coordinator.presente(self.mac)

    @property
    def mac_address(self) -> str:
        return self.mac

    @property
    def ip_address(self) -> str | None:
        c = self.cliente
        return c.ip if c and c.ip else None

    @property
    def hostname(self) -> str | None:
        c = self.cliente
        return c.nome if c and c.nome else None

    @property
    def icon(self) -> str:
        c = self.cliente
        if not self.is_connected:
            return "mdi:lan-disconnect"
        return "mdi:wifi" if c and c.via == "wifi" else "mdi:lan-connect"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.cliente
        if c is None:
            return {}
        attrs: dict[str, Any] = {"conexao": c.via or None, "ip_fixo": c.ip_fixo}
        if c.via == "wifi":
            attrs.update(
                ponto_de_acesso=c.ap_nome,
                ssid=c.ssid,
                banda=c.banda,
                sinal_dbm=c.sinal_dbm,
                qualidade_pct=c.qualidade,
                taxa_rx_mbps=c.taxa_rx_mbps,
                taxa_tx_mbps=c.taxa_tx_mbps,
                conectado_ha_s=c.conectado_s,
            )
        return attrs
