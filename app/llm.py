"""LLM layer. INTERFACE ONLY: implementation is being built (see CLAUDE.md > Contracts).

Every call carries a deterministic `call_id` such as "maya-leo/turn-03/maya" so a live run can be
recorded and replayed exactly. After a relay answer, the orchestrator appends a branch suffix,
e.g. "maya-leo/b1/turn-04/leo".
"""

from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLM(Protocol):
    async def complete_json(self, *, call_id: str, system: str, messages: list[dict],
                            schema: type[T]) -> T:
        """Return the reply parsed into `schema`. Never raises on bad model JSON: retries,
        then falls back (see implementation notes)."""
        ...

    async def complete_text(self, *, call_id: str, system: str, messages: list[dict]) -> str:
        ...


def get_llm() -> LLM:
    """Live provider if MODE=live and a key is set; otherwise the replay provider."""
    raise NotImplementedError
