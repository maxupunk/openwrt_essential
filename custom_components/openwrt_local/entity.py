"""Bases das entidades: uma para os aparelhos OpenWrt, outra para os clientes da rede."""
from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.modelo import Cliente, EstadoAparelho
from .const import CHAVE_ROTEADOR, DOMAIN
from .coordinator import ConfigOpenWrt, CoordenadorRede


def id_dispositivo(entry_id: str, chave: str) -> tuple[str, str]:
    return (DOMAIN, f"{entry_id}_{chave}")


class EntidadeAparelho(CoordinatorEntity[CoordenadorRede]):
    """Entidade de um roteador/AP. ``chave`` = roteador ou id da subentrada."""

    _attr_has_entity_name = True

    def __init__(self, coord: CoordenadorRede, chave: str, sufixo: str) -> None:
        super().__init__(coord)
        self.chave = chave
        entry = coord.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{chave}_{sufixo}"
        self._attr_translation_key = sufixo
        estado = coord.estado(chave)
        self._attr_device_info = DeviceInfo(
            identifiers={id_dispositivo(entry.entry_id, chave)},
            name=estado.nome if estado else (entry.title if chave == CHAVE_ROTEADOR else coord.nomes_subentradas.get(chave)),
            manufacturer="OpenWrt",
            model=estado.modelo if estado else None,
            sw_version=estado.versao if estado else None,
            configuration_url=f"{coord.urls.get(chave, '')}/cgi-bin/luci/",
            via_device=None if chave == CHAVE_ROTEADOR else id_dispositivo(entry.entry_id, CHAVE_ROTEADOR),
        )

    @property
    def estado(self) -> EstadoAparelho | None:
        return self.coordinator.estado(self.chave)

    @property
    def available(self) -> bool:
        return super().available and self.estado is not None


class EntidadeCliente(CoordinatorEntity[CoordenadorRede]):
    """Entidade de um cliente da rede, no dispositivo identificado pelo MAC."""

    _attr_has_entity_name = True

    def __init__(self, coord: CoordenadorRede, mac: str, sufixo: str | None) -> None:
        super().__init__(coord)
        self.mac = mac
        entry = coord.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{mac}" + (f"_{sufixo}" if sufixo else "")
        if sufixo:
            self._attr_translation_key = sufixo
        conhecido = coord.conhecidos.get(mac)
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, mac)},
            name=(conhecido.nome if conhecido and conhecido.nome else mac.upper()),
            via_device=id_dispositivo(entry.entry_id, CHAVE_ROTEADOR),
        )

    @property
    def cliente(self) -> Cliente | None:
        return self.coordinator.cliente(self.mac)


def ouvir_novos_clientes(entry: ConfigOpenWrt, adicionar: Callable[[Iterable[Entity]], None],
                         fabricar: Callable[[CoordenadorRede, str], Iterable[Entity]]) -> None:
    """Cria entidades para os clientes conhecidos agora e para os que surgirem (DRY entre plataformas)."""
    coord = entry.runtime_data
    criados: set[str] = set()

    @callback
    def _verificar() -> None:
        novos = [m for m in coord.conhecidos if m not in criados]
        if not novos:
            return
        criados.update(novos)
        adicionar([ent for mac in novos for ent in fabricar(coord, mac)])

    _verificar()
    entry.async_on_unload(coord.async_add_listener(_verificar))
