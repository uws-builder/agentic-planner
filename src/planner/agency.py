"""Agency buying rules, as compiled rules.

An agency applies these to every client account it manages (for example "we don't buy
publisher X" or "only these audience providers are approved"). They have the same shape
as brand guidelines, so they reuse the same Rule type: publisher exclusions and the
allowed audience provider(s), each hard or soft. They are loaded deterministically by
agency ID, and a person reviews them once when they are added.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from planner.guidelines import Rule


@dataclass(frozen=True)
class AgencyRuleSet:
    agency_id: str
    document_name: str
    version: str
    rules: tuple[Rule, ...]

    def rules_of(self, rule_type: str, strength: str | None = None) -> list[Rule]:
        return [
            r for r in self.rules
            if r.type == rule_type and (strength is None or r.strength == strength)
        ]

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AgencyRuleSet":
        doc = raw["document"]
        return cls(
            agency_id=raw["agency_id"],
            document_name=doc["name"],
            version=doc["version"],
            rules=tuple(Rule.from_dict(r) for r in raw["rules"]),
        )
