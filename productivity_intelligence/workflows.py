"""Workflow graph validation and the identifiers shared with skill launches."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from productivity_intelligence.api_types import ApiModel, BrowserId


class Step(ApiModel):
    task_id: BrowserId
    depends_on: list[BrowserId] = Field(default_factory=list, max_length=31)


class _StepIds(BaseModel):
    task_id: BrowserId
    depends_on: list[BrowserId] = Field(default_factory=list, max_length=31)


class WorkflowIds(BaseModel):
    """Validate identifiers in both workflow and skill snapshots, retaining the wire shape."""

    version: BrowserId
    steps: list[_StepIds] = Field(min_length=1, max_length=32)


class StartWorkflow(ApiModel):
    goal_id: UUID
    steps: list[Step] = Field(min_length=1, max_length=32)
    max_parallel: int = Field(strict=True, ge=1, le=4, default=2)
    max_attempts: int = Field(strict=True, ge=1, le=5, default=3)

    @field_validator("steps")
    @classmethod
    def validate_dependencies(cls, steps: list[Step]) -> list[Step]:
        graph = {step.task_id: step.depends_on for step in steps}
        if len(graph) != len(steps):
            raise ValueError("Each task may appear only once.")
        for parents in graph.values():
            if len(set(parents)) != len(parents) or not set(parents) <= graph.keys():
                raise ValueError("Dependencies must be unique tasks in this workflow.")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError:
            raise ValueError("Task dependencies contain a cycle.") from None
        return steps


class RetryWorkflow(ApiModel):
    version: BrowserId
