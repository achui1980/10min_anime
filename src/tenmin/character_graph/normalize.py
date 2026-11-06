"""One owner for the two complete calls, including post-response repair."""

from collections.abc import Callable
from importlib.resources import files

from tenmin.config import ProviderConfig
from tenmin.script.llm import LLMError, LLMProvider, LLMResponseFormatError, LLMSchemaError
from tenmin.script.usage import UsageRecord, track_call

from .models import (
    GraphContractError,
    GraphProposal,
    SourceBundle,
    VerifiedGraph,
    canonical_json,
    validate_graph,
)


async def normalize_graph(
    sources: SourceBundle, *, provider: LLMProvider, model_config: ProviderConfig,
    usage: list[UsageRecord], on_event: Callable[[str], None] | None = None,
) -> VerifiedGraph:
    """Use a dedicated single-attempt provider; never echo model exception text."""
    if model_config.max_attempts != 1 or model_config.transport_max_attempts != 1:
        raise ValueError("character graph requires a single-attempt provider configuration")
    instruction = files("tenmin.character_graph").joinpath("prompts/normalize.md").read_text(
        encoding="utf-8",
    )
    # Excluded rows need dispositions, but their text is never model evidence.
    data = sources.model_dump(mode="json")
    data["records"] = [
        ({"id": r.id, "spoiler": r.spoiler, "ended": r.ended, "kind": r.kind}
         if r.spoiler or r.ended else r.model_dump(mode="json")) for r in sources.records
    ]
    user = "<character_sources_json>\n" + canonical_json(data) + "\n</character_sources_json>"
    feedback = ""
    for attempt in range(1, 3):
        if on_event is not None:
            on_event(f"character_graph subject={sources.subject_id} stage=normalize "
                     f"attempt={attempt}/2")
        try:
            proposal = await track_call(
                usage, provider, model_config, "character_graph",
                provider.complete(instruction, user + feedback, GraphProposal),
            )
            return validate_graph(proposal, sources)
        except GraphContractError as exc:
            code = exc.code
            error = exc
        except (LLMSchemaError, LLMResponseFormatError) as exc:
            code = "model_schema"
            error = exc
        except LLMError as exc:
            code = "model_failure"
            error = exc
        if on_event is not None:
            on_event(f"character_graph subject={sources.subject_id} stage=normalize "
                     f"attempt={attempt}/2 code={code}")
        feedback = f"\n上次契约失败代码：{code}。请根据完整来源重新整理，修正该错误。"
    raise error
