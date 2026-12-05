import json
from dataclasses import dataclass, field

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ALGORITHM = "EdDSA"   # Ed25519 signatures: small, fast, no parameter choices to get wrong


@dataclass
class SigningKey:
    kid: str                          # "key ID": a label that travels in the token header
    private_key: Ed25519PrivateKey     # a type annotation, not a secret  # gitleaks:allow

    @classmethod
    def generate(cls, kid: str) -> "SigningKey":
        return cls(kid, Ed25519PrivateKey.generate())

    @classmethod
    def from_pem(cls, kid: str, pem: bytes) -> "SigningKey":
        # in production the PEM comes from a secret manager, never from the repository
        return cls(kid, serialization.load_pem_private_key(pem, password=None))

    def public_jwk(self) -> dict:
        jwk = json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(self.private_key.public_key()))
        jwk.update({"kid": self.kid, "use": "sig", "alg": ALGORITHM})
        return jwk


@dataclass
class KeyRing:
    """Signs with the active key; publishes the active key AND older keys still in use."""
    active: SigningKey
    previous: list[SigningKey] = field(default_factory=list)
    upcoming: list[SigningKey] = field(default_factory=list)   # published, not yet signing

    def sign(self, claims: dict) -> str:
        return jwt.encode(claims, self.active.private_key, algorithm=ALGORITHM,
                          headers={"kid": self.active.kid})

    def jwks(self) -> dict:
        keys = [*self.upcoming, self.active, *self.previous]
        return {"keys": [k.public_jwk() for k in keys]}


def verify_with_jwks(token: str, jwks: dict, *, audience: str, issuer: str) -> dict:
    """What a verifying service does with the public JWKS document."""
    kid = jwt.get_unverified_header(token).get("kid")   # only used to PICK a key
    for jwk in jwt.PyJWKSet.from_dict(jwks).keys:
        if jwk.key_id == kid:
            return jwt.decode(token, jwk.key, algorithms=[ALGORITHM],   # algorithm stays fixed
                              audience=audience, issuer=issuer,
                              options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    raise jwt.InvalidTokenError("unknown signing key")
