"""Selfie verification behind a provider interface.

**This is a demo stub.** `DemoVerifier` only checks that the selfie is a real image; it does NOT
match the face to the profile photos or test liveness. A production deployment would plug a
third-party vendor (a liveness check plus face match) in behind `VerificationProvider`; see
docs/full-app-plan.md. The selfie is handled in memory only: it is never stored.
"""

from dataclasses import dataclass
from typing import Protocol

from app.images import clean_jpeg

DEMO_NOTE = "Demo check only: no face matching was done. Production uses a liveness vendor."


@dataclass(frozen=True)
class VerificationResult:
    status: str          # "demo_verified" here; a real vendor adds e.g. "verified" / "failed"
    provider: str
    note: str


class VerificationProvider(Protocol):
    def verify(self, selfie: bytes) -> VerificationResult:
        """Check a selfie. Raises app.images.ImageRejected if it isn't a usable image."""
        ...


class DemoVerifier:
    """Accepts any readable image. Clearly not a security control; it exists to show the flow."""
    name = "demo"

    def verify(self, selfie: bytes) -> VerificationResult:
        clean_jpeg(selfie)                    # raises ImageRejected on non-images; result discarded
        return VerificationResult("demo_verified", self.name, DEMO_NOTE)


def get_verifier() -> VerificationProvider:
    """The configured provider. Only the demo one exists today."""
    return DemoVerifier()
