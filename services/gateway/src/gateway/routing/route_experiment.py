import hashlib
from dataclasses import dataclass
from enum import StrEnum


class ExperimentArm(StrEnum):
    CONTROL = "control"
    VARIANT = "variant"


@dataclass(frozen=True, slots=True)
class RouteExperiment:
    # An A/B test: a sticky share of a team's users is served by another of its routes.
    variant_route: str
    variant_percent: int
    # Part of the hash, so a new test reshuffles users while a new percentage keeps each one in place.
    salt: str

    def arm_for(self, subject: str) -> ExperimentArm:
        digest = hashlib.sha256(f"{self.salt}|{subject}".encode()).digest()
        bucket = int.from_bytes(digest[:8], "big") % 100
        return ExperimentArm.VARIANT if bucket < self.variant_percent else ExperimentArm.CONTROL
