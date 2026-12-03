# Development Guidelines

## Architecture Rules

1 Dependencies must point inward.

Agent → Tools → Application → Domain

2 Domain must not depend on infrastructure.

3 Side effects belong to infrastructure.

4 Agents orchestrate but do not contain business logic.

---

## Coding Style

Prefer small functions.

Prefer dataclasses for data structures.

Avoid large utility modules.

Use explicit dependency injection.

---

## Testing

Domain functions should be unit tested.

Infrastructure should be tested using integration tests or fakes.

Agents should be tested using mocked tools.

Run tests from the `automation-agents` root. [pyproject.toml](../pyproject.toml)
specifies Python 3.11 or newer and pytest discovery under `tests/`. For a
focused repository-local unit test, use `python -m pytest <test-path>` with
an existing interpreter that has the required test dependencies.

For cross-repository M1 contract tests on Windows, use the existing
`..\AiAgents\.venv311\Scripts\python.exe` (Python 3.11.9 in the documented
setup). Follow the [AiAgents test setup](../../AiAgents/AGENTS.md#aktien_oop) for
dependency synchronization. From `automation-agents`, set `AI_AGENTS_ROOT`
to the root of the `AiAgents` checkout and use the
[protected M1 invocation](m1_data_quality.md#synthetische-verifikation).
Use `-B`, `-p no:cacheprovider` and a fresh temporary directory for `--basetemp`.
Keep the [isolation fixture](../tests/unit/scripts/m1_isolation.py) active.
Tests using that fixture skip when `AI_AGENTS_ROOT` is missing.
The [module selection](../tests/unit/scripts/conftest.py) and the individual test
fixtures show where the guard applies.

---

## Naming

Agents: *Agent  
Tools: *Tool  
Use Cases: *UseCase  
Ports: *Gateway or *Store