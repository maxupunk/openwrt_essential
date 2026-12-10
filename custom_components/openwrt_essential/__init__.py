"""OpenWrt Essential: presença, Wi-Fi por AP, reservas de IP e estado dos aparelhos via ubus."""
from __future__ import annotations

import ipaddress

import voluptuous as vol

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .api.modelo import normalizar_mac
from .api.ubus import ErroUbus
from .const import CHAVE_ROTEADOR, DOMAIN, SERVICO_REMOVER, SERVICO_RESERVAR
from .coordinator import ConfigOpenWrt, CoordenadorRede
from .entity import id_dispositivo

PLATAFORMAS = [Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER, Platform.SENSOR, Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    _registrar_servicos(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigOpenWrt) -> bool:
    coord = CoordenadorRede(hass, entry)
    await coord.async_carregar()
    await coord.async_config_entry_first_refresh()
    entry.runtime_data = coord
    _registrar_roteador(hass, entry, coord)
    entry.async_on_unload(entry.add_update_listener(_recarregar))
    await hass.config_entries.async_forward_entry_setups(entry, PLATAFORMAS)
    return True


def _registrar_roteador(hass: HomeAssistant, entry: ConfigOpenWrt, coord: CoordenadorRede) -> None:
    """Registra o roteador antes das plataformas: os APs apontam para ele (via_device_id)."""
    estado = coord.estado(CHAVE_ROTEADOR)
    disp = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={id_dispositivo(entry.entry_id, CHAVE_ROTEADOR)},
        name=estado.nome if estado else entry.title,
        manufacturer="OpenWrt",
        model=estado.modelo if estado else None,
        sw_version=estado.versao if estado else None,
        configuration_url=f"{coord.urls.get(CHAVE_ROTEADOR, '')}/cgi-bin/luci/",
    )
    coord.id_dispositivo_roteador = disp.id


async def _recarregar(hass: HomeAssistant, entry: ConfigOpenWrt) -> None:
    # opções e subentradas (APs) mudam o que é lido: recarrega
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigOpenWrt) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATAFORMAS)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ConfigOpenWrt,
                                           device: dr.DeviceEntry) -> bool:
    """Permite apagar clientes antigos; roteador e APs saem removendo a (sub)entrada."""
    macs = [normalizar_mac(v) for t, v in device.connections if t == dr.CONNECTION_NETWORK_MAC]
    macs = [m for m in macs if m]
    if not macs:
        return False
    for mac in macs:
        entry.runtime_data.esquecer(mac)
    return True


# ----------------------------------------------------------------------
# serviços
# ----------------------------------------------------------------------
def _coordenador(hass: HomeAssistant, call: ServiceCall) -> CoordenadorRede:
    entradas = [e for e in hass.config_entries.async_loaded_entries(DOMAIN)]
    if not entradas:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="sem_roteador")
    alvo = call.data.get("rede")
    if alvo:
        entradas = [e for e in entradas if e.entry_id == alvo]
        if not entradas:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="sem_roteador")
    return entradas[0].runtime_data


def _mac(valor: str) -> str:
    mac = normalizar_mac(valor)
    if not mac:
        raise vol.Invalid("MAC inválido")
    return mac


def _ip(valor: str) -> str:
    return str(ipaddress.IPv4Address(valor.strip()))


def _registrar_servicos(hass: HomeAssistant) -> None:
    async def reservar(call: ServiceCall) -> None:
        coord = _coordenador(hass, call)
        mac = call.data["mac"]
        cliente = coord.cliente(mac)
        nome = call.data.get("nome") or (cliente.nome if cliente else "") or mac
        ip = call.data.get("ip") or (cliente.ip if cliente else "")
        if not ip:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="sem_ip",
                                         translation_placeholders={"mac": mac})
        try:
            await coord.reservar_ip(mac, ip, nome)
        except ErroUbus as err:
            raise HomeAssistantError(str(err)) from err

    async def remover(call: ServiceCall) -> None:
        coord = _coordenador(hass, call)
        try:
            await coord.remover_reserva(call.data["mac"])
        except ErroUbus as err:
            raise HomeAssistantError(str(err)) from err

    hass.services.async_register(DOMAIN, SERVICO_RESERVAR, reservar, schema=vol.Schema({
        vol.Required("mac"): _mac,
        vol.Optional("ip"): _ip,
        vol.Optional("nome"): cv.string,
        vol.Optional("rede"): cv.string,
    }))
    hass.services.async_register(DOMAIN, SERVICO_REMOVER, remover, schema=vol.Schema({
        vol.Required("mac"): _mac,
        vol.Optional("rede"): cv.string,
    }))
