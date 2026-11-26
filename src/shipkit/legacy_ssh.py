"""구버전 OpenSSH 서버 호환 (서버 연결 설정의 '레거시 SSH 호환', 서버마다 따로 켬).

paramiko 5 는 SHA-1 을 쓰는 알고리즘(ssh-rsa 호스트 키·서명, diffie-hellman-*-sha1 키 교환)을 라이브러리에서 지웠다.
OpenSSH 7.2 미만 서버는 호스트 키를 ssh-rsa(SHA-1 서명)로만 내고 server-sig-algs 도 보내지 않으므로
  1) 호스트 키 협상에서 "Incompatible ssh peer (no acceptable host key)" 로 실패하고,
  2) 그걸 넘겨도 RSA 키 로그인에서 paramiko 가 rsa-sha2-512 로 서명해 서버가 거절한다.

여기 클래스는 켠 서버의 연결에만 쓴다. paramiko 의 기본 Transport·RSAKey 는 건드리지 않으므로 다른 서버는 그대로다.
SHA-1 알고리즘은 각 목록의 맨 뒤에 붙인다: 서버가 SHA-2 를 알면 늘 그쪽을 고르고, SHA-1 밖에 모를 때만 내려간다
(키 교환은 diffie-hellman-group-exchange-sha256 등 기본 목록이 먼저). group1-sha1(1024비트)·ssh-dss 는 넣지 않는다.
"""
from __future__ import annotations

from hashlib import sha1

import paramiko
from cryptography.hazmat.primitives import hashes
from paramiko.kex_gex import KexGexSHA256
from paramiko.kex_group14 import KexGroup14SHA256

SHA1_HOST_KEYS = ("ssh-rsa",)
SHA1_KEX = ("diffie-hellman-group14-sha1", "diffie-hellman-group-exchange-sha1")   # 이 순서로, 기본 목록 뒤에


class LegacyRSAKey(paramiko.RSAKey):
    """ssh-rsa(SHA-1) 서명도 만들고 검증하는 RSA 키 (서버 호스트 키 검증·내 키로 로그인 서명)."""
    HASHES = dict(paramiko.RSAKey.HASHES, **{"ssh-rsa": hashes.SHA1, "ssh-rsa-cert-v01@openssh.com": hashes.SHA1})


class KexGroup14SHA1(KexGroup14SHA256):
    name = "diffie-hellman-group14-sha1"
    hash_algo = sha1


class KexGexSHA1(KexGexSHA256):
    name = "diffie-hellman-group-exchange-sha1"
    hash_algo = sha1


def _append(base, extra) -> tuple:
    return tuple(base) + tuple(x for x in extra if x not in base)


class LegacyTransport(paramiko.Transport):
    """기본 알고리즘 목록 뒤에 SHA-1 알고리즘을 덧붙인 Transport (클래스 속성만 바꿔 이 연결에만 적용)."""
    _preferred_keys = _append(paramiko.Transport._preferred_keys, SHA1_HOST_KEYS)
    _preferred_kex = _append(paramiko.Transport._preferred_kex, SHA1_KEX)
    _preferred_pubkeys = _append(paramiko.Transport._preferred_pubkeys, ("ssh-rsa",))
    _key_info = dict(paramiko.Transport._key_info,
                     **{"ssh-rsa": LegacyRSAKey, "ssh-rsa-cert-v01@openssh.com": LegacyRSAKey})
    _kex_info = dict(paramiko.Transport._kex_info, **{KexGroup14SHA1.name: KexGroup14SHA1, KexGexSHA1.name: KexGexSHA1})

    @property
    def preferred_pubkeys(self):
        # RSA 키 로그인 서명: 서버가 server-sig-algs 를 보내면 그 안에서 우리 순서(SHA-2 먼저)로 고르고,
        # 보내지 않으면(OpenSSH 7.2 미만) paramiko 는 우리 목록의 첫 RSA 알고리즘을 쓰므로 ssh-rsa 를 앞으로 옮긴다
        algos = super().preferred_pubkeys
        if "ssh-rsa" in algos and not self.server_extensions.get("server-sig-algs"):
            algos = ("ssh-rsa",) + tuple(a for a in algos if a != "ssh-rsa")
        return algos


def legacy_key(key: paramiko.PKey) -> paramiko.PKey:
    """RSA 키면 ssh-rsa(SHA-1) 서명도 할 수 있는 LegacyRSAKey 로 바꾼다 (다른 종류는 그대로)."""
    if isinstance(key, paramiko.RSAKey) and not isinstance(key, LegacyRSAKey):
        legacy = LegacyRSAKey(key=key.key)
        legacy.public_blob = key.public_blob   # 인증서(-cert.pub)를 같이 읽었으면 그대로
        return legacy
    return key
