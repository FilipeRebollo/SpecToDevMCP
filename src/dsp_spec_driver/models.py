"""Typed models shared by the MCP tools, the store and the validators.

Models named ``*In`` are what the agent may send. They reject unknown fields, so the agent cannot
smuggle in extra data or set fields that only the server controls.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Excerpt = Annotated[str, StringConstraints(min_length=1, max_length=20000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Phase(StrEnum):
    INTAKE = "intake"
    REQUIREMENTS = "requirements"
    DISCOVERY = "discovery"
    DESIGN = "design"
    BUILD = "build"
    TEST = "test"
    RELEASE = "release"
    DONE = "done"


PHASES = list(Phase)


class Finding(Strict):
    """One validator result. Every failure tells the agent what to do next."""

    rule: str
    severity: Literal["error", "warning"] = "error"
    item: str
    reason: str
    next_action: str


# --- Documents -------------------------------------------------------------------------------------


class Document(Strict):
    id: str
    kind: Literal["fsd", "guideline"]
    path: str
    sha256: str
    registered_at: str
    version: int = 1
    notes: list[str] = []


class Section(Strict):
    id: str
    document_id: str
    order: int
    number: str
    title: str


class Item(Strict):
    """The smallest traceable piece of a document: a table row, bullet or sentence."""

    id: str
    document_id: str
    section_id: str
    order: int
    kind: Literal["row", "bullet", "sentence"]
    text: str
    removed: bool = False
    dismissed_reason: str | None = None
    dismissed_text: str | None = None  # text at the time of dismissal; a change makes it stale


# --- Requirements, questions, decisions --------------------------------------------------------------

RequirementType = Literal["field", "rule", "filter", "grain", "source", "security", "nonfunctional"]


class RequirementIn(Strict):
    id: str | None = Field(None, description="Leave empty to create. Set to update an existing requirement.")
    type: RequirementType
    statement: str = Field("", max_length=2000, description="One atomic requirement in one sentence. Optional for type 'field'.")
    item_id: str | None = Field(None, description="FSD item this comes from, such as S03.02.")
    quote: str | None = Field(None, max_length=500, description="Word-for-word quote from that item. Optional for type 'field' if the item contains field_name.")
    decision_id: str | None = Field(None, description="Approved decision, only when there is no FSD item.")
    priority: Literal["must", "should", "could"] = "must"
    field_name: str | None = Field(None, max_length=128, description="Required for type 'field'.")
    data_type: str | None = Field(None, max_length=60, description="Only if the FSD states it.")
    entity: str | None = Field(None, max_length=128, description="Required for type 'source'.")
    grain_keys: list[Name] = Field([], description="Required for type 'grain': the fields that identify a row.")


class Requirement(RequirementIn):
    id: str
    based_on: str  # hash of the FSD item or decision when saved


class DismissedItems(Strict):
    item_ids: list[str] = Field(min_length=1, max_length=100)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=300)]


class FieldTable(Strict):
    """Turns the rows of an FSD field table into requirements. Every filled column must be named in one of the lists."""

    first_item: str = Field(description="First and last row that you have read, in the same section.")
    last_item: str
    name_column: str = Field(description="Column header, exactly as in the item text.")
    type_columns: list[str] = Field([], max_length=4, description="Joined with a space, such as type and length.")
    rule_columns: list[str] = Field([], max_length=6, description="Each filled cell also becomes a 'rule' with the cell as its quote.")
    no_rule_values: list[str] = Field([], max_length=30, description="Cells of rule_columns that state no rule, such as '1:1'.")
    ignore_columns: list[str] = Field([], max_length=20, description="Columns that ask for nothing. The user sees this list.")
    skip_items: list[str] = Field([], max_length=100, description="Rows that need another treatment. They stay open.")


class QuestionIn(Strict):
    text: Text
    options: list[Annotated[str, StringConstraints(max_length=200)]] = Field([], max_length=6)
    blocking: bool = True
    affects: list[str] = Field([], max_length=30, description="IDs of FSD items or requirements. Such items wait for the answer.")


class Question(QuestionIn):
    id: str
    answer: str | None = None
    answered_by: str | None = None
    channel: str | None = None


class DecisionIn(Strict):
    id: str | None = Field(None, description="Leave empty to create. Set to change a decision.")
    context: Text
    options: list[Text] = Field(min_length=2, max_length=6)
    choice: Text = Field(description="Must be one of the options.")
    reason: Text
    requirement_ids: list[str] = []
    question_id: str | None = None
    allows: list[str] = Field(
        [],
        max_length=30,
        description=(
            "Exceptions this decision permits once approved. Format 'column:VIEW.COLUMN', "
            "'window_function:VIEW.COLUMN', 'cross_join:VIEW.NODE', 'filter:VIEW.NODE', "
            "'calculation:VIEW.COLUMN', 'setting:VIEW.persisted', 'requirement:any'."
        ),
    )


class Decision(DecisionIn):
    id: str
    author: str
    created_at: str


# --- Discovery ----------------------------------------------------------------------------------------


class ObjectColumn(Strict):
    name: Name
    type: str | None = Field(None, max_length=60)
    key: bool = False


class CapturedColumn(ObjectColumn):
    label: str = ""


class Capture(Strict):
    """An object definition that a hook saw in a Datasphere response. Metadata only."""

    name: str
    space: str = ""
    type: str = ""
    columns: list[CapturedColumn]
    sources: list[str] = []
    joins: list[str] = []
    steps: list[str] = []
    full: str = ""
    tool: str = ""
    query: str = ""
    at: str = ""
    seq: int = 0

    @property
    def id(self) -> str:
        return f"{self.space}.{self.name}"


class DiscoveredObjectIn(Strict):
    name: Name
    space: str = Field("", max_length=128, description="Filled in from the stored definition.")
    type: str = Field("", max_length=60)
    columns: list[ObjectColumn] = Field([], max_length=2000, description="Leave empty: filled in from the stored definition.")
    verdict: Literal["reuse", "rejected"]
    reason: str = Field("", max_length=500, description="Required when rejected.")


class CallEvidence(Strict):
    """A call the agent made with the Datasphere MCP server."""

    tool: Name
    query: Annotated[str, StringConstraints(min_length=1, max_length=2000)] = Field(
        description="Arguments or SQL sent to the tool."
    )
    executed_at: str = Field(description="ISO date and time of the call.")
    response_excerpt: Excerpt = Field(
        description="Relevant part of the response, copied as it is. Metadata and totals only, no business rows."
    )


class StoredEvidence(Strict):
    """A call that a hook has seen needs no evidence from the agent. Without hooks, all four fields are needed."""

    tool: str = Field("", max_length=128, description="Needed when a search found nothing, or when hooks are off.")
    query: str = Field("", max_length=2000)
    executed_at: str = Field("", max_length=40)
    response_excerpt: str = Field("", max_length=20000, description="Only when hooks are off: the part of the response with the names.")


class DiscoveryIn(StoredEvidence):
    requirement_ids: list[str] = Field(min_length=1, max_length=50)
    objects: list[DiscoveredObjectIn] = Field(
        [], max_length=50, description="Empty when the search found nothing."
    )


class Discovery(DiscoveryIn):
    id: str
    status: Literal["captured", "claimed"]


# --- Design -------------------------------------------------------------------------------------------

Cardinality = Literal[
    "MANY TO ONE", "MANY TO EXACT ONE", "MANY TO MANY", "ONE TO ONE", "ONE TO EXACT ONE", "ONE TO MANY",
    "EXACT ONE TO ONE", "EXACT ONE TO EXACT ONE", "EXACT ONE TO MANY",
]  # fmt: skip
NodeName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,60}$")]
Refs = Annotated[
    list[str], Field(max_length=20)
]


class ColumnPair(Strict):
    left: Name
    right: Name


class SourceNode(Strict):
    type: Literal["source"]
    name: NodeName
    object: Name = Field(description="Name of a discovered object marked 'reuse', or of another design object.")


class JoinNode(Strict):
    type: Literal["join"]
    name: NodeName
    left: NodeName
    right: NodeName
    join_type: Literal["inner", "left", "right", "full", "cross"]
    on: list[ColumnPair] = Field([], max_length=20)
    cardinality: Cardinality


class UnionInput(Strict):
    node: NodeName
    columns: dict[str, str] = Field(description="Union column name -> column name in this input.")


class UnionNode(Strict):
    type: Literal["union"]
    name: NodeName
    inputs: list[UnionInput] = Field(min_length=2, max_length=20)
    all: bool = True


class FilterNode(Strict):
    type: Literal["filter"]
    name: NodeName
    input: NodeName
    expression: Text
    mapped_to: Refs = []


class ProjectedColumn(Strict):
    column: Name = Field(description="Column in the input node.")
    rename_to: Name | None = None


class ProjectionNode(Strict):
    type: Literal["projection"]
    name: NodeName
    input: NodeName
    columns: list[ProjectedColumn] = Field(min_length=1, max_length=600)


class CalculatedColumn(Strict):
    name: Name
    type: Name
    expression: Text
    mapped_to: Refs = []


class CalculatedNode(Strict):
    type: Literal["calculated"]
    name: NodeName
    input: NodeName
    columns: list[CalculatedColumn] = Field(min_length=1, max_length=100)


class Aggregation(Strict):
    column: Name
    function: str = Field(max_length=20, description="SUM, COUNT, MIN or MAX.")


class AggregationNode(Strict):
    type: Literal["aggregation"]
    name: NodeName
    input: NodeName
    group_by: list[Name] = Field(max_length=200)
    aggregations: list[Aggregation] = Field(min_length=1, max_length=200)
    having: Text | None = None
    mapped_to: Refs = Field([], description="Needed when HAVING is used.")


Node = Annotated[
    SourceNode | JoinNode | UnionNode | FilterNode | ProjectionNode | CalculatedNode | AggregationNode,
    Field(discriminator="type"),
]


class OutputColumn(Strict):
    name: Name = Field(description="Technical name. Must exist in the last node.")
    business_name: str = Field("", max_length=128, description="Default: the field name in the FSD.")
    type: str = Field("", max_length=60, description="Default: the type the nodes return.")
    role: Literal["key", "attribute", "measure", "technical"]
    exposed: bool = Field(True, description="Technical columns must not be exposed.")
    mapped_to: Refs = []


class Association(Strict):
    name: NodeName
    target: Name
    kind: Literal["dimension", "text", "hierarchy"]
    on: list[ColumnPair] = Field(min_length=1, max_length=10)
    mapped_to: Refs = []


class Parameter(Strict):
    name: NodeName
    type: Name
    default: str | None = Field(None, max_length=200)
    mapped_to: Refs = []


class DesignObjectIn(Strict):
    name: Name
    business_name: Name
    type: Literal["graphical_view", "analytic_model"]
    space: Name
    layer: Name
    semantic_usage: Literal["fact", "dimension", "text", "hierarchy", "relational_dataset", "analytic_model"]
    justification: Text = Field(description="Why a new object is needed instead of reusing one.")
    discovery_ids: list[str] = Field(description="Discovery evidence (E-...) of the search for a reusable object.")
    grain: Text = Field(description="One row per ...")
    keys: list[Name] = Field(max_length=30)
    grain_mapped_to: Refs = []
    nodes: list[Node] = Field(min_length=1, max_length=60, description="In build order. The last one feeds the output.")
    columns: list[OutputColumn] = Field(min_length=1, max_length=600)
    associations: list[Association] = Field([], max_length=40)
    parameters: list[Parameter] = Field([], max_length=20)
    persisted: bool = False
    persisted_mapped_to: Refs = []
    data_access_control: Name | None = None
    access_control_mapped_to: Refs = []
    other_requirements: Refs = Field(
        [], description="Requirements met by the object as a whole, such as refresh or source requirements."
    )


class DesignChange(Strict):
    """Corrections to a saved or rejected object. Entries with a known name are replaced, new ones are added."""

    name: Name
    fields: dict[str, Any] = Field({}, description="Top-level fields to replace, such as grain or keys.")
    nodes: list[Node] = []
    columns: list[OutputColumn] = []
    associations: list[Association] = []
    parameters: list[Parameter] = []
    delete: list[str] = Field([], description="Such as 'columns.CUSTOMER_NAME' or 'nodes.Filter_1'.")


class DesignObject(DesignObjectIn):
    based_on: dict[str, str] = {}  # requirement or decision ID -> hash when saved


# --- Build, test, approvals -----------------------------------------------------------------------------


class BuiltJoin(Strict):
    join_type: Literal["inner", "left", "right", "full", "cross"]
    on: list[ColumnPair] = []


class BuildIn(StoredEvidence):
    object: Name
    columns: list[ObjectColumn] = Field([], max_length=2000, description="Leave empty: filled in from the stored definition.")
    sources: list[Name] = Field([], max_length=60, description="Only if the stored definition does not show them.")
    joins: list[BuiltJoin] | None = Field(None, description="Send when the definition shows joins.")


class Build(BuildIn):
    capture_seq: int = 0
    status: Literal["captured", "claimed"]
    based_on: str
    differences: list[str] = []


class TestResultIn(CallEvidence):
    status: Literal["pass", "fail"]
    actual: Annotated[str, StringConstraints(min_length=1, max_length=500)]


class TestIn(Strict):
    id: str | None = Field(None, description="Leave empty to create. Set to add a result to an existing test.")
    requirement_ids: list[str] = Field(min_length=1, max_length=30)
    object: Name
    kind: Literal["field", "rule", "filter", "grain", "source", "security", "nonfunctional"]
    steps: Text
    expected: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    result: TestResultIn | None = None


class Test(TestIn):
    __test__ = False
    id: str
    evidence_status: Literal["captured", "claimed"] | None = None
    based_on: dict[str, str] = {}


Subject = Literal["requirements", "design", "rules", "decision", "question", "waiver"]


class Approval(Strict):
    id: str  # "<subject>:<target>"
    subject: Subject
    target: str
    content_hash: str
    channel: Literal["in_chat", "signed"]
    approver: str
    approved_at: str
    comment: str = ""
    log_head: str = ""
    signature: str | None = None


class ApprovalRequest(Strict):
    id: str
    subject: Subject
    target: str
    reason: str = ""
    requested_at: str
