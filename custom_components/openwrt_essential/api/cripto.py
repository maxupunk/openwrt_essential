"""SHA-512 crypt ($6$), o formato de senha que o rpcd do OpenWrt aceita.

O módulo ``crypt`` saiu do Python 3.13, então o algoritmo é implementado aqui
seguindo a especificação de Ulrich Drepper ("Unix crypt using SHA-256 and
SHA-512"). Os testes usam os vetores oficiais da especificação.
"""
from __future__ import annotations

import hashlib
import secrets

_ALFABETO = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_ROUNDS_PADRAO = 5000
_ORDEM = (
    (0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4), (47, 5, 26), (6, 27, 48),
    (28, 49, 7), (50, 8, 29), (9, 30, 51), (31, 52, 10), (53, 11, 32), (12, 33, 54), (34, 55, 13),
    (56, 14, 35), (15, 36, 57), (37, 58, 16), (59, 17, 38), (18, 39, 60), (40, 61, 19), (62, 20, 41),
)


def _b64(b2: int, b1: int, b0: int, n: int) -> str:
    w = (b2 << 16) | (b1 << 8) | b0
    out = []
    for _ in range(n):
        out.append(_ALFABETO[w & 0x3F])
        w >>= 6
    return "".join(out)


def _repetir(bloco: bytes, tamanho: int) -> bytes:
    return (bloco * (tamanho // 64 + 1))[:tamanho]


def sha512_crypt(senha: str, sal: str, rounds: int | None = None) -> str:
    """Hash no formato ``$6$[rounds=N$]sal$hash``."""
    p = senha.encode()
    s = sal.encode()[:16]
    r = _ROUNDS_PADRAO if rounds is None else max(1000, min(999_999_999, rounds))

    b = hashlib.sha512(p + s + p).digest()
    a = hashlib.sha512(p + s)
    a.update(_repetir(b, len(p)))
    i = len(p)
    while i:
        a.update(b if i & 1 else p)
        i >>= 1
    a_dig = a.digest()

    dp = hashlib.sha512(p * len(p)).digest()
    p_seq = _repetir(dp, len(p))
    ds = hashlib.sha512(s * (16 + a_dig[0])).digest()
    s_seq = _repetir(ds, len(s))

    c = a_dig
    for n in range(r):
        h = hashlib.sha512()
        h.update(p_seq if n & 1 else c)
        if n % 3:
            h.update(s_seq)
        if n % 7:
            h.update(p_seq)
        h.update(c if n & 1 else p_seq)
        c = h.digest()

    corpo = "".join(_b64(c[x], c[y], c[z], 4) for x, y, z in _ORDEM) + _b64(0, 0, c[63], 2)
    prefixo = "$6$" if rounds is None else f"$6$rounds={r}$"
    return f"{prefixo}{s.decode()}${corpo}"


def gerar_segredo(tamanho: int = 40) -> str:
    """Senha aleatória para o usuário dedicado (só caracteres seguros em UCI)."""
    return "".join(secrets.choice(_ALFABETO[2:]) for _ in range(tamanho))


def gerar_sal() -> str:
    return "".join(secrets.choice(_ALFABETO) for _ in range(16))
