"""Modelo de dados da rede e a consolidação dos aparelhos (lógica pura)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


def normalizar_mac(mac: str) -> str:
    m = (mac or "").strip().lower().replace("-", ":")
    return m if _MAC.match(m) else ""


def qualidade_pct(sinal_dbm: float | None) -> int | None:
    """Qualidade aproximada do sinal: -50 dBm ou melhor = 100%, -100 dBm = 0%."""
    if sinal_dbm is None:
        return None
    return max(0, min(100, int(round(2 * (sinal_dbm + 100)))))


@dataclass(frozen=True)
class RadioWifi:
    interface: str
    ssid: str
    canal: int | None
    frequencia_mhz: int | None
    banda: str


@dataclass(frozen=True)
class Associacao:
    mac: str
    interface: str
    ssid: str
    banda: str
    sinal_dbm: int | None
    ruido_dbm: int | None
    inativo_ms: int | None
    conectado_s: int | None
    taxa_rx_mbps: float | None
    taxa_tx_mbps: float | None


@dataclass(frozen=True)
class Lease:
    mac: str
    ip: str
    nome: str
    expira_s: int | None


@dataclass(frozen=True)
class ReservaIp:
    secao: str
    mac: str
    ip: str
    nome: str


@dataclass(frozen=True)
class Armazenamento:
    total_mb: float
    usado_mb: float
    livre_mb: float

    @property
    def uso_pct(self) -> float | None:
        return round(100.0 * self.usado_mb / self.total_mb, 1) if self.total_mb else None


@dataclass(frozen=True)
class ContadoresCpu:
    """Totais de /proc/stat (jiffies): uso = 1 - Δocioso/Δtotal entre duas leituras."""
    total: int
    ocioso: int


def uso_cpu_pct(anterior: ContadoresCpu | None, atual: ContadoresCpu | None) -> float | None:
    if anterior is None or atual is None:
        return None
    d_total = atual.total - anterior.total
    if d_total <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (1 - (atual.ocioso - anterior.ocioso) / d_total))), 1)


@dataclass
class EstadoAparelho:
    nome: str
    modelo: str
    firmware: str
    versao: str
    uptime_s: int
    carga_1m: float | None
    memoria_pct: float | None
    radios: list[RadioWifi]
    associacoes: list[Associacao]
    kernel: str = ""
    alvo: str = ""
    carga_5m: float | None = None
    carga_15m: float | None = None
    memoria: Armazenamento | None = None
    swap: Armazenamento | None = None
    disco_raiz: Armazenamento | None = None
    disco_tmp: Armazenamento | None = None
    cpu: ContadoresCpu | None = None
    temperatura_c: float | None = None
    wan: dict | None = None
    leases: list[Lease] | None = None
    reservas: list[ReservaIp] | None = None
    arp_ativos: dict[str, str] | None = None  # MAC → IP

    @property
    def e_roteador(self) -> bool:
        return self.leases is not None


@dataclass
class Cliente:
    mac: str
    nome: str = ""
    ip: str = ""
    conectado: bool = False
    via: str = ""  # "wifi" | "cabo"
    ap_id: str | None = None  # chave do aparelho onde está associado
    ap_nome: str = ""
    ssid: str = ""
    banda: str = ""
    sinal_dbm: int | None = None
    taxa_rx_mbps: float | None = None
    taxa_tx_mbps: float | None = None
    conectado_s: int | None = None
    reserva: ReservaIp | None = None

    @property
    def qualidade(self) -> int | None:
        return qualidade_pct(self.sinal_dbm)

    @property
    def ip_fixo(self) -> bool:
        return self.reserva is not None


@dataclass
class EstadoRede:
    aparelhos: dict[str, EstadoAparelho] = field(default_factory=dict)  # chave → estado (None se offline)
    clientes: dict[str, Cliente] = field(default_factory=dict)


# inatividade acima disso = associação "fantasma" (o aparelho saiu sem desassociar)
INATIVO_MAX_MS = 5 * 60 * 1000


def consolidar(aparelhos: dict[str, EstadoAparelho | None], so_wifi: set[str] | frozenset[str] = frozenset()) -> EstadoRede:
    """Junta leases, reservas, ARP e associações Wi-Fi de todos os aparelhos.

    Um cliente associado a mais de um AP (roaming em curso) fica no de melhor sinal.
    ``so_wifi``: MACs já vistos no Wi-Fi; para eles a tabela ARP (que guarda
    entradas por minutos depois que o aparelho sai) não conta como presença.
    """
    rede = EstadoRede(aparelhos={k: v for k, v in aparelhos.items() if v is not None})
    clientes = rede.clientes

    def obter(mac: str) -> Cliente:
        if mac not in clientes:
            clientes[mac] = Cliente(mac=mac)
        return clientes[mac]

    for estado in rede.aparelhos.values():
        if not estado.e_roteador:
            continue
        for r in estado.reservas or []:
            c = obter(r.mac)
            c.reserva = r
            c.nome = c.nome or r.nome
            c.ip = c.ip or r.ip
        for le in estado.leases or []:
            c = obter(le.mac)
            c.ip = le.ip or c.ip
            if le.nome and le.nome != "*":
                c.nome = le.nome if not c.reserva else (c.nome or le.nome)
        for mac, ip in (estado.arp_ativos or {}).items():
            c = obter(mac)
            c.ip = c.ip or ip
            if mac not in so_wifi:
                c.conectado, c.via = True, "cabo"

    for chave, estado in rede.aparelhos.items():
        for a in estado.associacoes:
            if not a.mac or (a.inativo_ms is not None and a.inativo_ms > INATIVO_MAX_MS):
                continue
            c = obter(a.mac)
            if c.via == "wifi" and (c.sinal_dbm or -999) >= (a.sinal_dbm or -999):
                continue
            c.conectado, c.via = True, "wifi"
            c.ap_id, c.ap_nome = chave, estado.nome
            c.ssid, c.banda = a.ssid, a.banda
            c.sinal_dbm = a.sinal_dbm
            c.taxa_rx_mbps, c.taxa_tx_mbps = a.taxa_rx_mbps, a.taxa_tx_mbps
            c.conectado_s = a.conectado_s
    return rede
