"""Cliente JSON-RPC do ubus (``/ubus`` do uhttpd/rpcd).

Não depende do Home Assistant: o transporte HTTP é injetado (inversão de
dependência), o que permite testar com um transporte falso.
"""
from __future__ import annotations

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from typing import Any

SESSAO_ANONIMA = "0" * 32
TEMPO_SESSAO_S = 3600

# códigos de retorno do ubus (libubus: enum ubus_msg_status)
UBUS_OK = 0
UBUS_SEM_DADOS = 5  # UBUS_STATUS_NO_DATA (ex.: dhcp sem leases)
UBUS_SEM_PERMISSAO = 6
UBUS_NAO_ENCONTRADO = 4

Transporte = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ErroUbus(Exception):
    """Erro genérico de uma chamada ubus."""


class ErroConexao(ErroUbus):
    """Aparelho inacessível ou resposta inválida."""


class ErroAutenticacao(ErroUbus):
    """Usuário ou senha recusados."""


class ErroPermissao(ErroUbus):
    """A sessão não tem permissão para o objeto/método (ACL)."""


class ClienteUbus:
    """Sessão autenticada com relogin automático quando expira."""

    def __init__(self, transporte: Transporte, usuario: str, senha: str) -> None:
        self._transporte = transporte
        self._usuario = usuario
        self._senha = senha
        self._sessao: str | None = None
        self._ids = itertools.count(1)
        self._trava = asyncio.Lock()

    @property
    def usuario(self) -> str:
        return self._usuario

    async def _rpc(self, metodo: str, params: list[Any]) -> Any:
        pedido = {"jsonrpc": "2.0", "id": next(self._ids), "method": metodo, "params": params}
        try:
            resposta = await self._transporte(pedido)
        except ErroUbus:
            raise
        except Exception as err:  # noqa: BLE001 - qualquer falha de rede vira ErroConexao
            raise ErroConexao(str(err) or type(err).__name__) from err
        if not isinstance(resposta, dict):
            raise ErroConexao("resposta inválida do ubus")
        if "error" in resposta:
            erro = resposta["error"] or {}
            if erro.get("code") == -32002:  # Access denied: sessão inválida ou expirada
                raise ErroPermissao(erro.get("message", "Access denied"))
            raise ErroUbus(f"{erro.get('code')}: {erro.get('message')}")
        return resposta.get("result")

    async def entrar(self) -> None:
        resultado = await self._rpc(
            "call",
            [SESSAO_ANONIMA, "session", "login",
             {"username": self._usuario, "password": self._senha, "timeout": TEMPO_SESSAO_S}],
        )
        codigo, dados = _desempacotar(resultado)
        if codigo != UBUS_OK or not dados or "ubus_rpc_session" not in dados:
            raise ErroAutenticacao(f"login recusado para '{self._usuario}'")
        self._sessao = dados["ubus_rpc_session"]

    async def chamar(self, objeto: str, metodo: str, args: dict[str, Any] | None = None,
                     opcional: bool = False) -> dict[str, Any]:
        """Chama ``objeto.metodo``. Com ``opcional``, ausência/sem dados devolve {}."""
        async with self._trava:
            if self._sessao is None:
                await self.entrar()
        for tentativa in (1, 2):
            try:
                resultado = await self._rpc("call", [self._sessao, objeto, metodo, args or {}])
            except ErroPermissao:
                if tentativa == 2:
                    raise
                async with self._trava:
                    await self.entrar()
                continue
            codigo, dados = _desempacotar(resultado)
            if codigo == UBUS_OK:
                return dados or {}
            if codigo == UBUS_SEM_PERMISSAO:
                if tentativa == 1:
                    async with self._trava:
                        await self.entrar()
                    continue
                raise ErroPermissao(f"sem permissão para {objeto}.{metodo}")
            if opcional and codigo in (UBUS_SEM_DADOS, UBUS_NAO_ENCONTRADO):
                return {}
            raise ErroUbus(f"{objeto}.{metodo} retornou código {codigo}")
        raise ErroPermissao(f"sem permissão para {objeto}.{metodo}")  # pragma: no cover


def _desempacotar(resultado: Any) -> tuple[int, dict[str, Any] | None]:
    if not isinstance(resultado, list) or not resultado:
        raise ErroConexao("resultado ubus inesperado")
    codigo = int(resultado[0])
    dados = resultado[1] if len(resultado) > 1 and isinstance(resultado[1], dict) else None
    return codigo, dados


def transporte_aiohttp(sessao_http: Any, url: str, verificar_ssl: bool = False,
                       tempo_limite: float = 10.0) -> Transporte:
    """Transporte HTTP usando uma ``aiohttp.ClientSession`` já existente."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=tempo_limite)

    async def enviar(pedido: dict[str, Any]) -> dict[str, Any]:
        async with sessao_http.post(url, json=pedido, ssl=None if verificar_ssl else False,
                                    timeout=timeout) as resp:
            if resp.status != 200:
                raise ErroConexao(f"HTTP {resp.status}")
            return await resp.json(content_type=None)

    return enviar
