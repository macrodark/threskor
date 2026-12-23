"""Standalone FIPS 204 ML DSA digital signature module.

Pure Python standard library implementation of NIST FIPS 204 (ML DSA 44, ML DSA 65,
and ML DSA 87) supporting key generation, signing, and signature verification.
This module is isolated: it has no external dependencies, performs no network or
filesystem operations, and keeps all parameter tables immutable.
"""

import hashlib
import os

Q = 8380417
N = 256
D = 13
ROOT_OF_UNITY = 1753
INV_N = 8347681  # modular inverse of 256 modulo Q


def _bitrev8(value: int) -> int:
    out = 0
    for _ in range(8):
        out = (out << 1) | (value & 1)
        value >>= 1
    return out


ZETAS: tuple[int, ...] = tuple(pow(ROOT_OF_UNITY, _bitrev8(i), Q) for i in range(N))


class MLDSAParams:
    """Immutable parameter set definition for FIPS 204."""

    __slots__ = ("name", "tau", "lam", "gamma1", "gamma2", "k", "l", "eta", "omega")

    def __init__(
        self,
        name: str,
        tau: int,
        lam: int,
        gamma1: int,
        gamma2: int,
        k: int,
        l: int,
        eta: int,
        omega: int,
    ) -> None:
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "tau", tau)
        object.__setattr__(self, "lam", lam)
        object.__setattr__(self, "gamma1", gamma1)
        object.__setattr__(self, "gamma2", gamma2)
        object.__setattr__(self, "k", k)
        object.__setattr__(self, "l", l)
        object.__setattr__(self, "eta", eta)
        object.__setattr__(self, "omega", omega)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("MLDSAParams instances are immutable.")

    @property
    def beta(self) -> int:
        return self.tau * self.eta

    @property
    def c_tilde_bytes(self) -> int:
        return self.lam // 4

    @property
    def pk_bytes(self) -> int:
        return 32 + 32 * self.k * (23 - D)

    @property
    def sk_bytes(self) -> int:
        eta_bits = (2 * self.eta).bit_length()
        return 32 + 32 + 64 + 32 * ((self.l + self.k) * eta_bits + D * self.k)

    @property
    def sig_bytes(self) -> int:
        z_bits = 1 + (self.gamma1 - 1).bit_length()
        return self.c_tilde_bytes + self.l * 32 * z_bits + self.omega + self.k


PARAMS: dict[str, MLDSAParams] = {
    "ML-DSA-44": MLDSAParams(
        name="ML-DSA-44",
        tau=39,
        lam=128,
        gamma1=1 << 17,
        gamma2=(Q - 1) // 88,
        k=4,
        l=4,
        eta=2,
        omega=80,
    ),
    "ML-DSA-65": MLDSAParams(
        name="ML-DSA-65",
        tau=49,
        lam=192,
        gamma1=1 << 19,
        gamma2=(Q - 1) // 32,
        k=6,
        l=5,
        eta=4,
        omega=55,
    ),
    "ML-DSA-87": MLDSAParams(
        name="ML-DSA-87",
        tau=60,
        lam=256,
        gamma1=1 << 19,
        gamma2=(Q - 1) // 32,
        k=8,
        l=7,
        eta=2,
        omega=75,
    ),
}

PK_SIZE_TO_VARIANT: dict[int, str] = {p.pk_bytes: name for name, p in PARAMS.items()}


def get_params(variant: str) -> MLDSAParams:
    if variant not in PARAMS:
        raise ValueError("Unsupported ML DSA parameter set: %s" % variant)
    return PARAMS[variant]


def detect_variant_from_pk(pk: bytes) -> str | None:
    if not isinstance(pk, (bytes, bytearray)):
        return None
    return PK_SIZE_TO_VARIANT.get(len(pk))


def _constant_time_eq(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= x ^ y
    return diff == 0


def _shake256(data: bytes, length: int) -> bytes:
    return hashlib.shake_256(data).digest(length)


def _mod_pm(r: int, alpha: int) -> int:
    r %= alpha
    if r > (alpha >> 1):
        r -= alpha
    return r


def _mod_pm_q(r: int) -> int:
    r %= Q
    if r > (Q - 1) // 2:
        r -= Q
    return r


def _inf_norm_poly(poly: list[int]) -> int:
    return max(abs(_mod_pm_q(c)) for c in poly)


def _inf_norm_vec(vec: list[list[int]]) -> int:
    return max(_inf_norm_poly(p) for p in vec)


def _ntt(poly: list[int]) -> list[int]:
    w = [c % Q for c in poly]
    m = 0
    length = 128
    while length >= 1:
        start = 0
        while start < N:
            m += 1
            zeta = ZETAS[m]
            for j in range(start, start + length):
                t = (zeta * w[j + length]) % Q
                w[j + length] = (w[j] - t) % Q
                w[j] = (w[j] + t) % Q
            start += 2 * length
        length >>= 1
    return w


def _inv_ntt(poly: list[int]) -> list[int]:
    w = [c % Q for c in poly]
    m = 256
    length = 1
    while length < N:
        start = 0
        while start < N:
            m -= 1
            zeta = Q - ZETAS[m]
            for j in range(start, start + length):
                t = w[j]
                w[j] = (t + w[j + length]) % Q
                w[j + length] = (zeta * (t - w[j + length])) % Q
            start += 2 * length
        length <<= 1
    return [(c * INV_N) % Q for c in w]


def _poly_add(a: list[int], b: list[int]) -> list[int]:
    return [(x + y) % Q for x, y in zip(a, b)]


def _poly_sub(a: list[int], b: list[int]) -> list[int]:
    return [(x - y) % Q for x, y in zip(a, b)]


def _poly_mul_ntt(a: list[int], b: list[int]) -> list[int]:
    return [(x * y) % Q for x, y in zip(a, b)]


def _mat_vec_mul_ntt(mat: list[list[list[int]]], vec: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for row in mat:
        acc = [0] * N
        for a_poly, v_poly in zip(row, vec):
            for idx in range(N):
                acc[idx] = (acc[idx] + a_poly[idx] * v_poly[idx]) % Q
        out.append(acc)
    return out


def _power2round(r: int) -> tuple[int, int]:
    r_plus = r % Q
    r0 = _mod_pm(r_plus, 1 << D)
    r1 = (r_plus - r0) >> D
    return r1, r0


def _decompose(r: int, gamma2: int) -> tuple[int, int]:
    r_plus = r % Q
    two_g2 = 2 * gamma2
    r0 = _mod_pm(r_plus, two_g2)
    if r_plus - r0 == Q - 1:
        return 0, r0 - 1
    return (r_plus - r0) // two_g2, r0


def _high_bits(r: int, gamma2: int) -> int:
    return _decompose(r, gamma2)[0]


def _low_bits(r: int, gamma2: int) -> int:
    return _decompose(r, gamma2)[1]


def _make_hint(z: int, r: int, gamma2: int) -> int:
    r1 = _high_bits(r, gamma2)
    v1 = _high_bits(r + z, gamma2)
    return 1 if r1 != v1 else 0


def _use_hint(h: int, r: int, gamma2: int) -> int:
    m = (Q - 1) // (2 * gamma2)
    r1, r0 = _decompose(r, gamma2)
    if h == 1:
        if r0 > 0:
            return (r1 + 1) % m
        return (r1 - 1) % m
    return r1


def _simple_bit_pack(poly: list[int], b: int) -> bytes:
    bl = b.bit_length()
    acc = 0
    for idx in range(N - 1, -1, -1):
        acc = (acc << bl) | poly[idx]
    return acc.to_bytes(32 * bl, "little")


def _bit_pack(poly: list[int], a: int, b: int) -> bytes:
    bl = (a + b).bit_length()
    acc = 0
    for idx in range(N - 1, -1, -1):
        acc = (acc << bl) | (b - poly[idx])
    return acc.to_bytes(32 * bl, "little")


def _simple_bit_unpack(data: bytes, b: int) -> list[int]:
    bl = b.bit_length()
    mask = (1 << bl) - 1
    val = int.from_bytes(data, "little")
    out = [0] * N
    for idx in range(N):
        out[idx] = val & mask
        val >>= bl
    return out


def _bit_unpack(data: bytes, a: int, b: int) -> list[int]:
    bl = (a + b).bit_length()
    mask = (1 << bl) - 1
    val = int.from_bytes(data, "little")
    out = [0] * N
    for idx in range(N):
        out[idx] = b - (val & mask)
        val >>= bl
    return out


def _hint_bit_pack(h: list[list[int]], omega: int, k: int) -> bytes:
    y = bytearray(omega + k)
    index = 0
    for i in range(k):
        for j in range(N):
            if h[i][j] != 0:
                y[index] = j
                index += 1
        y[omega + i] = index
    return bytes(y)


def _hint_bit_unpack(y: bytes, omega: int, k: int) -> list[list[int]] | None:
    if len(y) != omega + k:
        return None
    h = [[0] * N for _ in range(k)]
    index = 0
    for i in range(k):
        limit = y[omega + i]
        if limit < index or limit > omega:
            return None
        first = index
        while index < limit:
            if index > first and y[index - 1] >= y[index]:
                return None
            h[i][y[index]] = 1
            index += 1
    for i in range(index, omega):
        if y[i] != 0:
            return None
    return h


def _sample_in_ball(rho: bytes, tau: int) -> list[int]:
    # Squeeze enough bytes from SHAKE256 for sign bits and rejection sampling.
    stream_len = 512
    while True:
        stream = _shake256(rho, stream_len)
        signs = int.from_bytes(stream[:8], "little")
        pos = 8
        c = [0] * N
        ok = True
        for i in range(N - tau, N):
            while True:
                if pos >= len(stream):
                    ok = False
                    break
                j = stream[pos]
                pos += 1
                if j <= i:
                    break
            if not ok:
                break
            c[i] = c[j]
            c[j] = 1 - 2 * (signs & 1)
            signs >>= 1
        if ok:
            return c
        stream_len *= 2


def _rej_ntt_poly(seed: bytes) -> list[int]:
    stream_len = 840
    while True:
        stream = hashlib.shake_128(seed).digest(stream_len)
        poly: list[int] = []
        pos = 0
        limit = len(stream) - 2
        while len(poly) < N and pos < limit:
            b0 = stream[pos]
            b1 = stream[pos + 1]
            b2 = stream[pos + 2] & 0x7F
            pos += 3
            val = b0 | (b1 << 8) | (b2 << 16)
            if val < Q:
                poly.append(val)
        if len(poly) == N:
            return poly
        stream_len *= 2


def _rej_bounded_poly(seed: bytes, eta: int) -> list[int]:
    stream_len = 272 if eta == 2 else 544
    while True:
        stream = _shake256(seed, stream_len)
        poly: list[int] = []
        for byte in stream:
            z0 = byte & 0x0F
            z1 = byte >> 4
            if eta == 2:
                if z0 < 15:
                    poly.append(2 - (z0 % 5))
                    if len(poly) == N:
                        break
                if z1 < 15:
                    poly.append(2 - (z1 % 5))
                    if len(poly) == N:
                        break
            else:
                if z0 < 9:
                    poly.append(4 - z0)
                    if len(poly) == N:
                        break
                if z1 < 9:
                    poly.append(4 - z1)
                    if len(poly) == N:
                        break
        if len(poly) == N:
            return poly
        stream_len *= 2


def _expand_a(rho: bytes, k: int, l: int) -> list[list[list[int]]]:
    mat: list[list[list[int]]] = []
    for r in range(k):
        row: list[list[int]] = []
        for s in range(l):
            row.append(_rej_ntt_poly(rho + bytes([s, r])))
        mat.append(row)
    return mat


def _expand_s(rho_prime: bytes, params: MLDSAParams) -> tuple[list[list[int]], list[list[int]]]:
    s1 = [
        _rej_bounded_poly(rho_prime + r.to_bytes(2, "little"), params.eta)
        for r in range(params.l)
    ]
    s2 = [
        _rej_bounded_poly(rho_prime + (r + params.l).to_bytes(2, "little"), params.eta)
        for r in range(params.k)
    ]
    return s1, s2


def _expand_mask(rho_prime: bytes, mu: int, params: MLDSAParams) -> list[list[int]]:
    c = 1 + (params.gamma1 - 1).bit_length()
    out: list[list[int]] = []
    for r in range(params.l):
        seed = rho_prime + (mu + r).to_bytes(2, "little")
        buf = _shake256(seed, 32 * c)
        out.append(_bit_unpack(buf, params.gamma1 - 1, params.gamma1))
    return out


def _pk_encode(rho: bytes, t1: list[list[int]]) -> bytes:
    max_t1 = (1 << (23 - D)) - 1
    parts = [rho]
    for poly in t1:
        parts.append(_simple_bit_pack(poly, max_t1))
    return b"".join(parts)


def _pk_decode(pk: bytes, params: MLDSAParams) -> tuple[bytes, list[list[int]]]:
    rho = pk[:32]
    max_t1 = (1 << (23 - D)) - 1
    chunk = 32 * (23 - D)
    t1: list[list[int]] = []
    pos = 32
    for _ in range(params.k):
        t1.append(_simple_bit_unpack(pk[pos : pos + chunk], max_t1))
        pos += chunk
    return rho, t1


def _sk_encode(
    rho: bytes,
    key_k: bytes,
    tr: bytes,
    s1: list[list[int]],
    s2: list[list[int]],
    t0: list[list[int]],
    params: MLDSAParams,
) -> bytes:
    parts = [rho, key_k, tr]
    for poly in s1:
        parts.append(_bit_pack(poly, params.eta, params.eta))
    for poly in s2:
        parts.append(_bit_pack(poly, params.eta, params.eta))
    half_d = 1 << (D - 1)
    for poly in t0:
        parts.append(_bit_pack(poly, half_d - 1, half_d))
    return b"".join(parts)


def _sk_decode(
    sk: bytes, params: MLDSAParams
) -> tuple[bytes, bytes, bytes, list[list[int]], list[list[int]], list[list[int]]]:
    rho = sk[0:32]
    key_k = sk[32:64]
    tr = sk[64:128]
    pos = 128
    eta_chunk = 32 * (2 * params.eta).bit_length()
    s1: list[list[int]] = []
    for _ in range(params.l):
        s1.append(_bit_unpack(sk[pos : pos + eta_chunk], params.eta, params.eta))
        pos += eta_chunk
    s2: list[list[int]] = []
    for _ in range(params.k):
        s2.append(_bit_unpack(sk[pos : pos + eta_chunk], params.eta, params.eta))
        pos += eta_chunk
    t0_chunk = 32 * D
    half_d = 1 << (D - 1)
    t0: list[list[int]] = []
    for _ in range(params.k):
        t0.append(_bit_unpack(sk[pos : pos + t0_chunk], half_d - 1, half_d))
        pos += t0_chunk
    return rho, key_k, tr, s1, s2, t0


def _w1_encode(w1: list[list[int]], params: MLDSAParams) -> bytes:
    max_w1 = (Q - 1) // (2 * params.gamma2) - 1
    return b"".join(_simple_bit_pack(poly, max_w1) for poly in w1)


def _sig_encode(
    c_tilde: bytes, z: list[list[int]], h: list[list[int]], params: MLDSAParams
) -> bytes:
    parts = [c_tilde]
    for poly in z:
        parts.append(_bit_pack(poly, params.gamma1 - 1, params.gamma1))
    parts.append(_hint_bit_pack(h, params.omega, params.k))
    return b"".join(parts)


def _sig_decode(
    sig: bytes, params: MLDSAParams
) -> tuple[bytes, list[list[int]], list[list[int]] | None]:
    pos = params.c_tilde_bytes
    c_tilde = sig[:pos]
    z_chunk = 32 * (1 + (params.gamma1 - 1).bit_length())
    z: list[list[int]] = []
    for _ in range(params.l):
        z.append(_bit_unpack(sig[pos : pos + z_chunk], params.gamma1 - 1, params.gamma1))
        pos += z_chunk
    h = _hint_bit_unpack(sig[pos:], params.omega, params.k)
    return c_tilde, z, h


def keygen_internal(xi: bytes, variant: str = "ML-DSA-65") -> tuple[bytes, bytes]:
    """FIPS 204 Algorithm 6: ML DSA.KeyGen_internal."""
    params = get_params(variant)
    if not isinstance(xi, (bytes, bytearray)) or len(xi) != 32:
        raise ValueError("Seed xi must be 32 bytes.")
    expanded = _shake256(bytes(xi) + bytes([params.k, params.l]), 128)
    rho = expanded[0:32]
    rho_prime = expanded[32:96]
    key_k = expanded[96:128]
    a_hat = _expand_a(rho, params.k, params.l)
    s1, s2 = _expand_s(rho_prime, params)
    s1_hat = [_ntt(p) for p in s1]
    t_ntt = _mat_vec_mul_ntt(a_hat, s1_hat)
    t = [_poly_add(_inv_ntt(t_ntt[i]), s2[i]) for i in range(params.k)]
    t1: list[list[int]] = []
    t0: list[list[int]] = []
    for poly in t:
        p1 = [0] * N
        p0 = [0] * N
        for idx in range(N):
            p1[idx], p0[idx] = _power2round(poly[idx])
        t1.append(p1)
        t0.append(p0)
    pk = _pk_encode(rho, t1)
    tr = _shake256(pk, 64)
    sk = _sk_encode(rho, key_k, tr, s1, s2, t0, params)
    return pk, sk


def keygen(variant: str = "ML-DSA-65", seed: bytes | None = None) -> tuple[bytes, bytes]:
    """FIPS 204 Algorithm 1: ML DSA.KeyGen."""
    xi = os.urandom(32) if seed is None else bytes(seed)
    return keygen_internal(xi, variant=variant)


def sign_internal(
    sk: bytes,
    message_prime: bytes,
    rnd: bytes,
    variant: str = "ML-DSA-65",
    external_mu: bool = False,
) -> bytes:
    """FIPS 204 Algorithm 7: ML DSA.Sign_internal."""
    params = get_params(variant)
    if not isinstance(sk, (bytes, bytearray)) or len(sk) != params.sk_bytes:
        raise ValueError("Invalid secret key length.")
    if not isinstance(rnd, (bytes, bytearray)) or len(rnd) != 32:
        raise ValueError("Randomness rnd must be 32 bytes.")
    rho, key_k, tr, s1, s2, t0 = _sk_decode(bytes(sk), params)
    s1_hat = [_ntt(p) for p in s1]
    s2_hat = [_ntt(p) for p in s2]
    t0_hat = [_ntt(p) for p in t0]
    a_hat = _expand_a(rho, params.k, params.l)
    if external_mu:
        if len(message_prime) != 64:
            raise ValueError("External mu must be 64 bytes.")
        mu = bytes(message_prime)
    else:
        mu = _shake256(tr + bytes(message_prime), 64)
    rho_pp = _shake256(key_k + bytes(rnd) + mu, 64)
    kappa = 0
    while True:
        y = _expand_mask(rho_pp, kappa, params)
        y_hat = [_ntt(p) for p in y]
        w = [_inv_ntt(p) for p in _mat_vec_mul_ntt(a_hat, y_hat)]
        w1 = [[_high_bits(c, params.gamma2) for c in poly] for poly in w]
        c_tilde = _shake256(mu + _w1_encode(w1, params), params.c_tilde_bytes)
        c = _sample_in_ball(c_tilde, params.tau)
        c_hat = _ntt(c)
        cs1 = [_inv_ntt(_poly_mul_ntt(c_hat, p)) for p in s1_hat]
        cs2 = [_inv_ntt(_poly_mul_ntt(c_hat, p)) for p in s2_hat]
        z = [[_mod_pm_q(y[i][j] + cs1[i][j]) for j in range(N)] for i in range(params.l)]
        w_minus_cs2 = [_poly_sub(w[i], cs2[i]) for i in range(params.k)]
        r0 = [[_low_bits(c_val, params.gamma2) for c_val in poly] for poly in w_minus_cs2]
        if _inf_norm_vec(z) >= params.gamma1 - params.beta or _inf_norm_vec(r0) >= params.gamma2 - params.beta:
            kappa += params.l
            continue
        ct0 = [_inv_ntt(_poly_mul_ntt(c_hat, p)) for p in t0_hat]
        if _inf_norm_vec(ct0) >= params.gamma2:
            kappa += params.l
            continue
        h: list[list[int]] = []
        ones = 0
        for i in range(params.k):
            row_h = [0] * N
            for j in range(N):
                hint_bit = _make_hint(-ct0[i][j], w_minus_cs2[i][j] + ct0[i][j], params.gamma2)
                row_h[j] = hint_bit
                ones += hint_bit
            h.append(row_h)
        if ones > params.omega:
            kappa += params.l
            continue
        return _sig_encode(c_tilde, z, h, params)


def verify_internal(
    pk: bytes,
    message_prime: bytes,
    signature: bytes,
    variant: str = "ML-DSA-65",
    external_mu: bool = False,
) -> bool:
    """FIPS 204 Algorithm 8: ML DSA.Verify_internal."""
    if variant not in PARAMS:
        return False
    params = PARAMS[variant]
    if not isinstance(pk, (bytes, bytearray)) or len(pk) != params.pk_bytes:
        return False
    if not isinstance(signature, (bytes, bytearray)) or len(signature) != params.sig_bytes:
        return False
    if not isinstance(message_prime, (bytes, bytearray)):
        return False
    rho, t1 = _pk_decode(bytes(pk), params)
    c_tilde, z, h = _sig_decode(bytes(signature), params)
    if h is None:
        return False
    if _inf_norm_vec(z) >= params.gamma1 - params.beta:
        return False
    a_hat = _expand_a(rho, params.k, params.l)
    tr = _shake256(bytes(pk), 64)
    if external_mu:
        if len(message_prime) != 64:
            return False
        mu = bytes(message_prime)
    else:
        mu = _shake256(tr + bytes(message_prime), 64)
    c = _sample_in_ball(c_tilde, params.tau)
    c_hat = _ntt(c)
    z_hat = [_ntt(p) for p in z]
    az_ntt = _mat_vec_mul_ntt(a_hat, z_hat)
    t1_scaled_hat = [_ntt([(coeff << D) % Q for coeff in poly]) for poly in t1]
    w_approx = [
        _inv_ntt(_poly_sub(az_ntt[i], _poly_mul_ntt(c_hat, t1_scaled_hat[i])))
        for i in range(params.k)
    ]
    w1_prime = [
        [_use_hint(h[i][j], w_approx[i][j], params.gamma2) for j in range(N)]
        for i in range(params.k)
    ]
    c_tilde_prime = _shake256(mu + _w1_encode(w1_prime, params), params.c_tilde_bytes)
    return _constant_time_eq(c_tilde, c_tilde_prime)


def sign(
    sk: bytes,
    message: bytes,
    context: bytes = b"",
    variant: str = "ML-DSA-65",
    deterministic: bool = False,
    rnd: bytes | None = None,
) -> bytes:
    """FIPS 204 Algorithm 2: pure ML DSA.Sign."""
    if not isinstance(context, (bytes, bytearray)) or len(context) > 255:
        raise ValueError("Context must be at most 255 bytes.")
    if rnd is None:
        rnd_bytes = bytes(32) if deterministic else os.urandom(32)
    else:
        rnd_bytes = bytes(rnd)
    message_prime = b"\x00" + bytes([len(context)]) + bytes(context) + bytes(message)
    return sign_internal(sk, message_prime, rnd_bytes, variant=variant, external_mu=False)


def verify(
    pk: bytes,
    message: bytes,
    signature: bytes,
    context: bytes = b"",
    variant: str | None = None,
) -> bool:
    """FIPS 204 Algorithm 3: pure ML DSA.Verify. Returns False on any invalid input."""
    try:
        if not isinstance(context, (bytes, bytearray)) or len(context) > 255:
            return False
        if not isinstance(message, (bytes, bytearray)):
            return False
        resolved = variant if variant is not None else detect_variant_from_pk(pk)
        if resolved is None:
            return False
        message_prime = b"\x00" + bytes([len(context)]) + bytes(context) + bytes(message)
        return verify_internal(pk, message_prime, signature, variant=resolved, external_mu=False)
    except Exception:
        return False
