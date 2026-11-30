# CV-10-DT: optional sampling temperature for the assess path (determinism check)

Context: CV-10 round 319 (docs/runs/CV-10.md) found repeat-to-repeat variance in class-d silences
dominates the miss gap. No request sets a temperature today (`grep -rn temperature core app adapters`
is empty), so the provider default applies. This item adds an opt-in knob so a 3-repeat rerun can
check whether temperature 0 removes the variance before a repeat-vote is built.

Behaviour:
- `OpenAICompatibleLLM` and `AnthropicLLM` accept `temperature: float | None = None`; when set it is
  sent as `"temperature"` in the request payload, when `None` the payload is byte-identical to today.
- `build_llm(..., temperature=None)` passes it to either adapter.
- `landscape assess --temperature FLOAT` (range 0.0–1.0, validated) applies it to the extractor and
  verifier LLMs (local and `--cloud`). Default unset = unchanged behaviour.
- If the llm_call log records request parameters, temperature is included when set.

Seen: partial until a CV-10 rerun with `--temperature 0` is recorded in docs/runs/CV-10.md.
