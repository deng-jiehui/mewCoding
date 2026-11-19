"""任务合同、工作状态与证据接口；模型工具和会话接线由上层负责。"""

from mewcode.context.contract import (
    ContractRevisionError,
    apply_changes,
    create_contract,
    effective_requirements,
    from_dict,
    to_dict,
    update_contract,
)
from mewcode.context.model import (
    ContractConflict,
    ContractUpdate,
    Requirement,
    RequirementChange,
    RequirementSource,
    TaskContract,
)
from mewcode.context.evidence import (
    EvidenceRecord,
    EvidenceRef,
    EvidenceSlice,
    EvidenceStore,
    FileVersion,
    RepoSnapshot,
    capture_repository,
)
from mewcode.context.state import (
    StateChanges,
    StateRevisionError,
    StateStore,
    WorkItem,
    WorkingState,
    apply_state_changes,
    attach_evidence,
    create_state,
    refresh_evidence,
    state_from_dict,
    state_to_dict,
)

__all__ = [
    "ContractConflict", "ContractRevisionError", "ContractUpdate",
    "Requirement", "RequirementChange", "RequirementSource", "TaskContract",
    "apply_changes", "create_contract", "effective_requirements",
    "from_dict", "to_dict", "update_contract",
    "EvidenceRecord", "EvidenceRef", "EvidenceSlice", "EvidenceStore", "FileVersion",
    "RepoSnapshot", "StateChanges", "StateRevisionError", "StateStore",
    "WorkItem", "WorkingState", "apply_state_changes", "attach_evidence",
    "capture_repository", "create_state", "refresh_evidence",
    "state_from_dict", "state_to_dict",
]
