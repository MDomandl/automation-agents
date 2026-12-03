# Automation Agents

This repository contains a reusable architecture for building automation agents.

The goal is to create small, specialized agents that automate recurring tasks while remaining easy to test, extend and maintain.

See the [project status](docs/project-status.md) for the current state, safe workflow and open boundaries. For coding sessions, start with [AGENTS.md](AGENTS.md).

The local M190 source implements the **BT/RUN Agent** vertical slice, including previous-state seeding through the PortfolioStore snapshot interface. Integration completion and operational approval require separate verification. The agent orchestrates the following workflow:

1. Run the backtester
2. Run the runner
3. Compare decision bundles
4. Generate a report

---

# Architecture

**Target architecture.** Dependencies point inward from Agent → Tools → Application → Domain. Infrastructure adapters handle side effects at ports and are wired in the bootstrap. See the [development guidelines](docs/dev-guidelines.md#architecture-rules).

**Current implementation.** Process tools still import the concrete `SubprocessRunner`, and the BT/RUN Agent performs some filesystem access. See the [project boundary in the sibling checkout](../AiAgents/aktien_oop/docs/architecture.md#verantwortlichkeiten) for details.

Responsibilities:

Agent  
Orchestrates the workflow.

Tools  
Small reusable operations used by agents.

Application  
Use cases coordinating domain logic.

Domain  
Pure business logic without side effects.

Infrastructure  
External systems such as filesystem, subprocesses or APIs.

---

# Project Structure
app/
common/
domain/
application/
tools/
agents/
infrastructure/
bootstrap/

tests/
scripts/
docs/


---

# Running the agent
python scripts/run_bt_run_agent.py

---

# Goals

- clean architecture
- small, testable components
- dependency injection
- reusable automation agents

---

# Planned Agents

- Code Review Agent
- Theater Organization Agent
- Automation Agents for personal workflows
