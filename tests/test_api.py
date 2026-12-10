"""Testes da camada sem Home Assistant (api/): python -m unittest discover -s tests"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components", "openwrt_essential"))

from api import cripto, modelo, provisionamento  # noqa: E402
from api.openwrt import AparelhoOpenWrt  # noqa: E402
from api.ubus import ClienteUbus, ErroAutenticacao, ErroPermissao, ErroUbus  # noqa: E402


def rodar(coro):
    return asyncio.run(coro)


class RoteadorFalso:
    """Transporte que imita o ubus do OpenWrt, com sessões e um banco uci em memória."""

    def __init__(self, usuarios=None, respostas=None):
        self.usuarios = usuarios or {"root": "admin"}
        self.respostas = respostas or {}
        self.sessoes: set[str] = set()
        self.uci: dict[str, dict[str, dict]] = {"dhcp": {}, "rpcd": {}}
        self.arquivos: dict[str, str] = {}
        self.chamadas: list[tuple[str, str, dict]] = []
        self._n = 0

    async def __call__(self, pedido):
        sid, obj, metodo, args = pedido["params"]
        self.chamadas.append((obj, metodo, args))
        if (obj, metodo) == ("session", "login"):
            if self.usuarios.get(args["username"]) != args["password"]:
                return {"jsonrpc": "2.0", "id": pedido["id"], "result": [6]}
            self._n += 1
            s = f"{self._n:032x}"
            self.sessoes.add(s)
            return {"result": [0, {"ubus_rpc_session": s}]}
        if sid not in self.sessoes:
            return {"jsonrpc": "2.0", "id": pedido["id"], "error": {"code": -32002, "message": "Access denied"}}
        if (obj, metodo) == ("uci", "get"):
            vals = {k: v for k, v in self.uci.get(args["config"], {}).items()
                    if not args.get("type") or v[".type"] == args["type"]}
            return {"result": [0, {"values": vals}]}
        if (obj, metodo) == ("uci", "add"):
            self._n += 1
            nome = f"cfg{self._n:06x}"
            self.uci.setdefault(args["config"], {})[nome] = {".type": args["type"], **args["values"]}
            return {"result": [0, {"section": nome}]}
        if (obj, metodo) == ("uci", "set"):
            self.uci[args["config"]][args["section"]].update(args["values"])
            return {"result": [0]}
        if (obj, metodo) == ("uci", "delete"):
            self.uci[args["config"]].pop(args["section"], None)
            return {"result": [0]}
        if (obj, metodo) in (("uci", "commit"), ("rc", "init")):
            return {"result": [0]}
        if (obj, metodo) == ("file", "write"):
            self.arquivos[args["path"]] = args["data"]
            return {"result": [0]}
        r = self.respostas.get((obj, metodo, json.dumps(args, sort_keys=True))) or self.respostas.get((obj, metodo))
        if r is None:
            return {"result": [4]}  # não encontrado
        return {"result": [0, r]}


class TestCripto(unittest.TestCase):
    def test_vetores_da_especificacao(self):
        self.assertEqual(
            cripto.sha512_crypt("Hello world!", "saltstring"),
            "$6$saltstring$svn8UoSVapNtMuq1ukKS4tPQd8iKwSMHWjl/O817G3uBnIFNjnQJuesI68u4OTLiBFdcbYEdFCoEOfaS35inz1",
        )
        self.assertEqual(
            cripto.sha512_crypt("Hello world!", "saltstringsaltstring", 10000),
            "$6$rounds=10000$saltstringsaltst$OW1/O6BYHV6BcXZu8QVeXbDWra3Oeqh0sbHbbMCVNSnCM/UrjmM0Dp8vOuZeHBy/"
            "YTBmSK6H9qs/y3RnOaw5v.",
        )

    def test_segredo_aleatorio(self):
        a, b = cripto.gerar_segredo(), cripto.gerar_segredo()
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 40)
        self.assertTrue(all(ch.isalnum() for ch in a))


class TestClienteUbus(unittest.TestCase):
    def test_login_e_chamada(self):
        r = RoteadorFalso(respostas={("system", "board"): {"hostname": "Borda"}})
        c = ClienteUbus(r, "root", "admin")
        self.assertEqual(rodar(c.chamar("system", "board"))["hostname"], "Borda")

    def test_senha_errada(self):
        c = ClienteUbus(RoteadorFalso(), "root", "errada")
        with self.assertRaises(ErroAutenticacao):
            rodar(c.entrar())

    def test_relogin_quando_sessao_expira(self):
        r = RoteadorFalso(respostas={("system", "info"): {"uptime": 10}})
        c = ClienteUbus(r, "root", "admin")
        rodar(c.chamar("system", "info"))
        r.sessoes.clear()  # sessão expirou no roteador
        self.assertEqual(rodar(c.chamar("system", "info"))["uptime"], 10)
        self.assertEqual(sum(1 for o, m, _ in r.chamadas if m == "login"), 2)

    def test_opcional_e_obrigatorio(self):
        c = ClienteUbus(RoteadorFalso(), "root", "admin")
        self.assertEqual(rodar(c.chamar("luci-rpc", "getDHCPLeases", opcional=True)), {})
        with self.assertRaises(ErroUbus):
            rodar(c.chamar("luci-rpc", "getDHCPLeases"))


class TestProvisionamento(unittest.TestCase):
    """O script roda de verdade num sh, com um ``uci`` falso que registra as chamadas."""

    UCI_FALSO = r"""#!/bin/sh
echo "$*" >> "$LOG"
case "$*" in
  "-X show rpcd") cat "$RPCD" ;;
  "add rpcd login") echo cfgnovo ;;
esac
"""

    def _executar(self, rpcd_atual: str):
        pasta = tempfile.mkdtemp()
        bin_ = os.path.join(pasta, "bin")
        os.makedirs(bin_)
        for nome, corpo in (("uci", self.UCI_FALSO), ("rpcd", "#!/bin/sh\necho rpcd \"$*\" >> \"$LOG\"\n")):
            with open(os.path.join(bin_, nome), "w", newline="\n") as f:
                f.write(corpo)
        with open(os.path.join(pasta, "rpcd.txt"), "w", newline="\n") as f:
            f.write(rpcd_atual)
        scripts: list[str] = []

        async def executar(script: str) -> None:
            scripts.append(script)
            local = (script.replace(provisionamento.ARQUIVO_ACL.rsplit("/", 1)[0], pasta.replace("\\", "/") + "/acl")
                     .replace("/etc/init.d/rpcd", "sh bin/rpcd"))
            env = dict(os.environ, LOG="log.txt", RPCD="rpcd.txt", PATH="bin" + os.pathsep + os.environ["PATH"])
            r = subprocess.run([SH, "-c", "chmod +x bin/*; export PATH=\"$PWD/bin:$PATH\"; sh -s"], input=local,
                               cwd=pasta, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

        segredo = rodar(provisionamento.provisionar(executar, escrever_dhcp=self.escrever))
        with open(os.path.join(pasta, "log.txt")) as f:
            log = f.read().splitlines()
        with open(os.path.join(pasta, "acl", "homeassistant.json")) as f:
            acl = json.load(f)["homeassistant"]
        return segredo, scripts[0], log, acl

    @unittest.skipUnless(shutil.which("sh"), "sem sh")
    def test_cria_usuario_e_acl_minima(self):
        self.escrever = True
        segredo, script, log, acl = self._executar("rpcd.cfg01=login\nrpcd.cfg01.username='root'\n")
        self.assertNotIn(segredo, script)  # o aparelho só recebe o hash
        self.assertIn("set rpcd.cfgnovo.username=homeassistant", log)
        senha = next(l for l in log if l.startswith("set rpcd.cfgnovo.password="))
        self.assertTrue(senha.split("=", 1)[1].startswith("$6$"))
        self.assertFalse(any(l.startswith("delete") for l in log))  # o root fica intacto
        self.assertIn("commit rpcd", log)
        self.assertIn("rpcd reload", log)
        self.assertEqual(acl["write"]["uci"], ["dhcp"])
        self.assertNotIn("*", json.dumps(acl))

    @unittest.skipUnless(shutil.which("sh"), "sem sh")
    def test_reprovisionar_remove_antigos_e_ap_so_le(self):
        self.escrever = False
        atual = ("rpcd.cfg01=login\nrpcd.cfg01.username='root'\n"
                 "rpcd.cfg02=login\nrpcd.cfg02.username='homeassistant'\n"
                 "rpcd.cfg03=login\nrpcd.cfg03.username='homeassistant'\n")
        _, _, log, acl = self._executar(atual)
        self.assertEqual([l for l in log if l.startswith("delete")], ["delete rpcd.cfg02", "delete rpcd.cfg03"])
        self.assertNotIn("write", acl)

    def test_recusa_conteudo_inseguro(self):
        with self.assertRaises(ValueError):
            provisionamento.script_provisionamento({}, "$6$x'; reboot; '")


SH = shutil.which("sh") or "sh"


ASSOC_2G = {"results": [
    {"mac": "AA:AA:AA:AA:AA:01", "signal": -48, "noise": -95, "inactive": 120, "connected_time": 3600,
     "rx": {"rate": 144400}, "tx": {"rate": 173300}},
    {"mac": "AA:AA:AA:AA:AA:02", "signal": -80, "inactive": 400000},  # fantasma: inativo > 5 min
]}
ASSOC_5G_AP = {"results": [{"mac": "aa:aa:aa:aa:aa:01", "signal": -70, "inactive": 10, "rx": {"rate": 866700}}]}


def roteador_completo():
    return RoteadorFalso(respostas={
        ("system", "board"): {"hostname": "Borda", "model": "Bananapi BPI-R3", "kernel": "6.12",
                              "release": {"version": "25.12.6", "description": "OpenWrt 25.12.6", "target": "mediatek/filogic"}},
        ("system", "info"): {"uptime": 7200, "load": [65536, 32768, 0],
                             "memory": {"total": 2 * 1048576 * 1024, "available": 1048576 * 1024},
                             "root": {"total": 1024 * 100, "avail": 1024 * 75}, "tmp": {"total": 1024 * 50, "avail": 1024 * 50}},
        ("network.interface", "dump"): {"interface": [{"interface": "wan", "up": True, "proto": "dhcp",
                                                       "ipv4-address": [{"address": "200.1.2.3"}]}]},
        ("iwinfo", "devices"): {"devices": ["phy0-ap0"]},
        ("iwinfo", "info"): {"ssid": "Casa", "mode": "Master", "channel": 6, "frequency": 2437},
        ("iwinfo", "assoclist"): ASSOC_2G,
        ("luci-rpc", "getDHCPLeases"): {"dhcp_leases": [
            {"macaddr": "aa:aa:aa:aa:aa:01", "ipaddr": "10.0.0.50", "hostname": "celular"},
            {"macaddr": "bb:bb:bb:bb:bb:01", "ipaddr": "10.0.0.60", "hostname": "tv"},
        ]},
        ("file", "read", json.dumps({"path": "/proc/net/arp"}, sort_keys=True)): {"data":
            "IP address HW type Flags HW address Mask Device\n"
            "10.0.0.60 0x1 0x2 bb:bb:bb:bb:bb:01 * br-lan\n"
            "10.0.0.50 0x1 0x2 aa:aa:aa:aa:aa:01 * br-lan\n"
            "10.0.0.70 0x1 0x0 cc:cc:cc:cc:cc:01 * br-lan\n"},
        ("file", "read", json.dumps({"path": "/proc/stat"}, sort_keys=True)): {"data": "cpu  100 0 100 700 100 0 0 0 0 0\n"},
        ("file", "read", json.dumps({"path": "/sys/class/thermal/thermal_zone0/temp"}, sort_keys=True)): {"data": "52300\n"},
    })


class TestLeitura(unittest.TestCase):
    def test_estado_completo_do_roteador(self):
        e = rodar(AparelhoOpenWrt(ClienteUbus(roteador_completo(), "root", "admin")).ler_estado(True))
        self.assertEqual((e.nome, e.versao), ("Borda", "25.12.6"))
        self.assertEqual(e.carga_1m, 1.0)
        self.assertEqual(e.memoria.uso_pct, 50.0)
        self.assertEqual(e.disco_raiz.uso_pct, 25.0)
        self.assertEqual(e.temperatura_c, 52.3)
        self.assertEqual(e.cpu, modelo.ContadoresCpu(total=1000, ocioso=800))
        self.assertEqual(e.wan["ip"], "200.1.2.3")
        self.assertEqual(e.radios[0].banda, "2,4 GHz")
        self.assertEqual(e.associacoes[0].taxa_tx_mbps, 173.3)
        self.assertEqual(e.arp_ativos, {"bb:bb:bb:bb:bb:01": "10.0.0.60", "aa:aa:aa:aa:aa:01": "10.0.0.50"})

    def test_ap_sem_temperatura_nem_dhcp(self):
        r = roteador_completo()
        r.respostas.pop(("file", "read", json.dumps({"path": "/sys/class/thermal/thermal_zone0/temp"}, sort_keys=True)))
        e = rodar(AparelhoOpenWrt(ClienteUbus(r, "root", "admin")).ler_estado(False))
        self.assertIsNone(e.temperatura_c)
        self.assertIsNone(e.leases)
        self.assertFalse(e.e_roteador)

    def test_uso_de_cpu(self):
        a, b = modelo.ContadoresCpu(1000, 800), modelo.ContadoresCpu(2000, 1300)
        self.assertEqual(modelo.uso_cpu_pct(a, b), 50.0)
        self.assertIsNone(modelo.uso_cpu_pct(None, b))


class TestReservas(unittest.TestCase):
    def setUp(self):
        self.r = RoteadorFalso()
        self.ap = AparelhoOpenWrt(ClienteUbus(self.r, "root", "admin"))

    def test_reservar_atualizar_e_remover(self):
        rodar(self.ap.reservar_ip("AA-AA-AA-AA-AA-01", "10.0.0.50", "Celular da Ana"))
        (secao, v), = self.r.uci["dhcp"].items()
        self.assertEqual((v["mac"], v["ip"], v["name"]), ("aa:aa:aa:aa:aa:01", "10.0.0.50", "Celular-da-Ana"))
        rodar(self.ap.reservar_ip("aa:aa:aa:aa:aa:01", "10.0.0.51", "celular"))
        self.assertEqual(len(self.r.uci["dhcp"]), 1)
        self.assertEqual(self.r.uci["dhcp"][secao]["ip"], "10.0.0.51")
        rodar(self.ap.remover_reserva("aa:aa:aa:aa:aa:01"))
        self.assertEqual(self.r.uci["dhcp"], {})

    def test_conflito_de_ip(self):
        rodar(self.ap.reservar_ip("aa:aa:aa:aa:aa:01", "10.0.0.50", "a"))
        with self.assertRaises(ErroUbus):
            rodar(self.ap.reservar_ip("bb:bb:bb:bb:bb:01", "10.0.0.50", "b"))


class TestConsolidar(unittest.TestCase):
    def _estados(self):
        rot = rodar(AparelhoOpenWrt(ClienteUbus(roteador_completo(), "root", "admin")).ler_estado(True))
        r_ap = roteador_completo()
        r_ap.respostas[("system", "board")] = {"hostname": "AP-terraco"}
        r_ap.respostas[("iwinfo", "info")] = {"ssid": "Casa", "mode": "Master", "channel": 36, "frequency": 5180}
        r_ap.respostas[("iwinfo", "assoclist")] = ASSOC_5G_AP
        ap = rodar(AparelhoOpenWrt(ClienteUbus(r_ap, "root", "admin")).ler_estado(False))
        return rot, ap

    def test_roaming_fica_no_melhor_sinal_e_ignora_fantasma(self):
        rot, ap = self._estados()
        rede = modelo.consolidar({"roteador": rot, "ap1": ap})
        cel = rede.clientes["aa:aa:aa:aa:aa:01"]
        self.assertEqual((cel.ap_nome, cel.banda, cel.sinal_dbm, cel.ip), ("Borda", "2,4 GHz", -48, "10.0.0.50"))
        self.assertEqual(cel.qualidade, 100)
        self.assertNotIn("aa:aa:aa:aa:aa:02", rede.clientes)  # inativo > 5 min

    def test_cabo_pelo_arp_mas_nao_para_quem_e_wifi(self):
        rot, _ = self._estados()
        rot.associacoes = []  # celular saiu do Wi-Fi, mas a entrada ARP continua
        rede = modelo.consolidar({"roteador": rot}, so_wifi={"aa:aa:aa:aa:aa:01"})
        self.assertTrue(rede.clientes["bb:bb:bb:bb:bb:01"].conectado)  # TV no cabo
        self.assertEqual(rede.clientes["bb:bb:bb:bb:bb:01"].via, "cabo")
        self.assertFalse(rede.clientes["aa:aa:aa:aa:aa:01"].conectado)
        self.assertNotIn("cc:cc:cc:cc:cc:01", rede.clientes)  # ARP incompleto

    def test_aparelho_offline_fica_de_fora(self):
        rot, _ = self._estados()
        rede = modelo.consolidar({"roteador": rot, "ap1": None})
        self.assertEqual(list(rede.aparelhos), ["roteador"])


class TestNormalizacao(unittest.TestCase):
    def test_mac_e_qualidade(self):
        self.assertEqual(modelo.normalizar_mac("AA-BB-CC-DD-EE-FF"), "aa:bb:cc:dd:ee:ff")
        self.assertEqual(modelo.normalizar_mac("lixo"), "")
        self.assertEqual(modelo.qualidade_pct(-75), 50)
        self.assertEqual(modelo.qualidade_pct(-30), 100)


if __name__ == "__main__":
    unittest.main()
