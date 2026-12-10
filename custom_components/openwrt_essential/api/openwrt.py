"""Leituras e comandos de alto nível de um aparelho OpenWrt via ubus."""
from __future__ import annotations

import asyncio
from typing import Any

from .modelo import (
    Armazenamento,
    Associacao,
    ContadoresCpu,
    EstadoAparelho,
    Lease,
    RadioWifi,
    ReservaIp,
    normalizar_mac,
)
from .ubus import ClienteUbus, ErroPermissao, ErroUbus


ARQUIVO_TEMPERATURA = "/sys/class/thermal/thermal_zone0/temp"
# leituras que podem faltar sem derrubar a atualização (aparelho sem sensor, ACL antiga…)
OPCIONAIS = {"stat", "temp", "interfaces", "leases", "reservas", "arp"}


class AparelhoOpenWrt:
    """Fachada sobre o ubus de um roteador/AP (só o que a integração usa)."""

    def __init__(self, cliente: ClienteUbus) -> None:
        self._c = cliente

    # ------------------------------------------------------------------
    # leitura
    # ------------------------------------------------------------------
    async def placa(self) -> dict[str, Any]:
        return await self._c.chamar("system", "board")

    async def ler_estado(self, incluir_dhcp: bool) -> EstadoAparelho:
        """Lê tudo de uma vez (em paralelo) e monta o estado do aparelho."""
        tarefas = {
            "placa": self._c.chamar("system", "board"),
            "info": self._c.chamar("system", "info"),
            "interfaces": self._c.chamar("network.interface", "dump", opcional=True),
            "radios": self._radios(),
            "stat": self._c.chamar("file", "read", {"path": "/proc/stat"}, opcional=True),
            "temp": self._c.chamar("file", "read", {"path": ARQUIVO_TEMPERATURA}, opcional=True),
        }
        if incluir_dhcp:
            tarefas["leases"] = self._c.chamar("luci-rpc", "getDHCPLeases", opcional=True)
            tarefas["reservas"] = self._c.chamar("uci", "get", {"config": "dhcp", "type": "host"}, opcional=True)
            tarefas["arp"] = self._c.chamar("file", "read", {"path": "/proc/net/arp"}, opcional=True)
        valores = await asyncio.gather(*tarefas.values(), return_exceptions=True)
        for chave, v in zip(tarefas.keys(), valores):
            if isinstance(v, Exception) and chave not in OPCIONAIS:
                raise v
        r = {k: ({} if isinstance(v, Exception) else v) for k, v in zip(tarefas.keys(), valores)}
        placa, info = r["placa"], r["info"]
        radios, assoc = r["radios"]
        return EstadoAparelho(
            nome=placa.get("hostname") or "OpenWrt",
            modelo=placa.get("model") or placa.get("board_name") or "",
            firmware=(placa.get("release") or {}).get("description") or "",
            versao=(placa.get("release") or {}).get("version") or "",
            uptime_s=int(info.get("uptime") or 0),
            carga_1m=_carga(info, 0),
            carga_5m=_carga(info, 1),
            carga_15m=_carga(info, 2),
            memoria_pct=_memoria_pct(info),
            kernel=placa.get("kernel") or "",
            alvo=(placa.get("release") or {}).get("target") or "",
            memoria=_memoria(info),
            swap=_kb(info.get("swap"), "total", "free"),
            disco_raiz=_kb(info.get("root"), "total", "avail"),
            disco_tmp=_kb(info.get("tmp"), "total", "avail"),
            cpu=_cpu(r.get("stat") or {}),
            temperatura_c=_temperatura(r.get("temp") or {}),
            radios=radios,
            associacoes=assoc,
            wan=_wan(r["interfaces"]),
            leases=_leases(r.get("leases") or {}) if incluir_dhcp else None,
            reservas=_reservas(r.get("reservas") or {}) if incluir_dhcp else None,
            arp_ativos=_arp(r.get("arp") or {}) if incluir_dhcp else None,
        )

    async def _radios(self) -> tuple[list[RadioWifi], list[Associacao]]:
        devs = (await self._c.chamar("iwinfo", "devices", opcional=True)).get("devices") or []
        radios: list[RadioWifi] = []
        assoc: list[Associacao] = []
        for dev in devs:
            info, lista = await asyncio.gather(
                self._c.chamar("iwinfo", "info", {"device": dev}, opcional=True),
                self._c.chamar("iwinfo", "assoclist", {"device": dev}, opcional=True),
            )
            if (info.get("mode") or "").lower() not in ("master", "ap", ""):
                continue  # cliente/mesh: não é um AP
            radio = RadioWifi(
                interface=dev,
                ssid=info.get("ssid") or "",
                canal=info.get("channel"),
                frequencia_mhz=info.get("frequency"),
                banda=_banda(info.get("frequency")),
            )
            radios.append(radio)
            for c in lista.get("results") or []:
                assoc.append(Associacao(
                    mac=normalizar_mac(c.get("mac", "")),
                    interface=dev,
                    ssid=radio.ssid,
                    banda=radio.banda,
                    sinal_dbm=c.get("signal"),
                    ruido_dbm=c.get("noise"),
                    inativo_ms=c.get("inactive"),
                    conectado_s=c.get("connected_time"),
                    taxa_rx_mbps=_taxa((c.get("rx") or {}).get("rate")),
                    taxa_tx_mbps=_taxa((c.get("tx") or {}).get("rate")),
                ))
        return radios, assoc

    # ------------------------------------------------------------------
    # escrita: reservas de IP (uci dhcp host)
    # ------------------------------------------------------------------
    async def reservar_ip(self, mac: str, ip: str, nome: str) -> None:
        """Cria/atualiza a reserva do MAC e aplica (o rpcd recarrega o dnsmasq)."""
        mac = normalizar_mac(mac)
        existentes = _reservas(await self._c.chamar("uci", "get", {"config": "dhcp", "type": "host"}, opcional=True))
        conflito = next((r for r in existentes if r.ip == ip and r.mac != mac), None)
        if conflito:
            raise ErroUbus(f"o IP {ip} já está reservado para {conflito.nome or conflito.mac}")
        valores = {"name": _nome_dns(nome) or mac.replace(":", ""), "mac": mac, "ip": ip}
        atual = next((r for r in existentes if r.mac == mac), None)
        if atual:
            await self._c.chamar("uci", "set", {"config": "dhcp", "section": atual.secao, "values": valores})
        else:
            await self._c.chamar("uci", "add", {"config": "dhcp", "type": "host", "values": valores})
        await self._aplicar("dhcp")

    async def remover_reserva(self, mac: str) -> None:
        mac = normalizar_mac(mac)
        existentes = _reservas(await self._c.chamar("uci", "get", {"config": "dhcp", "type": "host"}, opcional=True))
        secoes = [r.secao for r in existentes if r.mac == mac]
        for secao in secoes:
            await self._c.chamar("uci", "delete", {"config": "dhcp", "section": secao})
        if secoes:
            await self._aplicar("dhcp")

    async def _aplicar(self, config: str) -> None:
        try:
            await self._c.chamar("uci", "commit", {"config": config})
        except ErroUbus:
            await self._c.chamar("uci", "revert", {"config": config}, opcional=True)
            raise


# ----------------------------------------------------------------------
# conversões (puras)
# ----------------------------------------------------------------------
def _carga(info: dict[str, Any], i: int) -> float | None:
    load = info.get("load") or []
    return round(load[i] / 65536.0, 2) if len(load) > i else None


def _kb(bloco: Any, total: str, livre: str) -> Armazenamento | None:
    """Blocos do system.info (root, tmp, swap) vêm em KiB."""
    if not isinstance(bloco, dict) or not bloco.get(total):
        return None
    t = bloco[total] / 1024.0
    lv = (bloco.get(livre) or 0) / 1024.0
    return Armazenamento(total_mb=round(t, 1), usado_mb=round(t - lv, 1), livre_mb=round(lv, 1))


def _memoria(info: dict[str, Any]) -> Armazenamento | None:
    mem = info.get("memory") or {}
    if not mem.get("total"):
        return None
    disponivel = mem.get("available", (mem.get("free") or 0) + (mem.get("buffered") or 0) + (mem.get("cached") or 0))
    t, d = mem["total"] / 1048576.0, disponivel / 1048576.0  # bytes → MiB
    return Armazenamento(total_mb=round(t, 1), usado_mb=round(t - d, 1), livre_mb=round(d, 1))


def _cpu(dados: dict[str, Any]) -> ContadoresCpu | None:
    for linha in (dados.get("data") or "").splitlines():
        if linha.startswith("cpu "):
            v = [int(x) for x in linha.split()[1:]]
            ocioso = v[3] + (v[4] if len(v) > 4 else 0)  # idle + iowait
            return ContadoresCpu(total=sum(v[:8]), ocioso=ocioso)
    return None


def _temperatura(dados: dict[str, Any]) -> float | None:
    try:
        return round(int((dados.get("data") or "").strip()) / 1000.0, 1)
    except ValueError:
        return None


def _memoria_pct(info: dict[str, Any]) -> float | None:
    mem = info.get("memory") or {}
    total = mem.get("total")
    livre = mem.get("available", (mem.get("free") or 0) + (mem.get("buffered") or 0) + (mem.get("cached") or 0))
    if not total:
        return None
    return round(100.0 * (total - livre) / total, 1)


def _banda(freq: Any) -> str:
    try:
        f = int(freq)
    except (TypeError, ValueError):
        return ""
    if f >= 5925:
        return "6 GHz"
    if f >= 4900:
        return "5 GHz"
    return "2,4 GHz"


def _taxa(kbps: Any) -> float | None:
    try:
        return round(int(kbps) / 1000.0, 1)
    except (TypeError, ValueError):
        return None


def _wan(dump: dict[str, Any]) -> dict[str, Any] | None:
    for iface in dump.get("interface") or []:
        if iface.get("interface") == "wan":
            ipv4 = (iface.get("ipv4-address") or [{}])[0].get("address")
            return {"conectada": bool(iface.get("up")), "ip": ipv4, "protocolo": iface.get("proto"),
                    "uptime_s": iface.get("uptime")}
    return None


def _leases(dados: dict[str, Any]) -> list[Lease]:
    out = []
    for item in dados.get("dhcp_leases") or []:
        mac = normalizar_mac(item.get("macaddr", ""))
        if mac:
            out.append(Lease(mac=mac, ip=item.get("ipaddr") or "", nome=item.get("hostname") or "",
                             expira_s=item.get("expires")))
    return out


def _reservas(dados: dict[str, Any]) -> list[ReservaIp]:
    out = []
    for secao, valores in (dados.get("values") or {}).items():
        macs = valores.get("mac") or ""
        for mac in macs if isinstance(macs, list) else macs.split():
            mac = normalizar_mac(mac)
            if mac:
                out.append(ReservaIp(secao=secao, mac=mac, ip=valores.get("ip") or "", nome=valores.get("name") or ""))
    return out


def _arp(dados: dict[str, Any]) -> dict[str, str]:
    """MAC → IP das entradas ARP completas (flag 0x2)."""
    ativos: dict[str, str] = {}
    for linha in (dados.get("data") or "").splitlines()[1:]:
        partes = linha.split()
        try:
            completa = len(partes) >= 4 and int(partes[2], 16) & 0x2
        except ValueError:
            continue
        if completa:
            mac = normalizar_mac(partes[3])
            if mac and mac != "00:00:00:00:00:00":
                ativos[mac] = partes[0]
    return ativos


def _nome_dns(nome: str) -> str:
    """Nome válido para o dnsmasq: letras, números e hífen."""
    limpo = "".join(ch if ch.isascii() and (ch.isalnum() or ch == "-") else "-" for ch in nome.strip())
    return "-".join(p for p in limpo.split("-") if p)[:63]


__all__ = ["AparelhoOpenWrt", "ErroPermissao"]
