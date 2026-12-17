from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from Api.m5_situation_review_policy import ReviewMode


def _utc_invitation_expiry(value: datetime | None) -> str | None:
    if value is None:
        return None
    utc_value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return utc_value.isoformat().replace('+00:00', 'Z')


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str | None = None
    email: str | None = None
    created_at: datetime
    role_id: int | None
    job_description: str | None
    raw_position: str | None = None
    raw_duties: str | None
    normalized_duties: str | None = None
    role_selected: str | None = None
    role_selected_code: str | None = None
    role_confidence: float | None = None
    role_rationale: str | None = None
    role_consistency_status: str | None = None
    role_consistency_comment: str | None = None
    active_profile_id: int | None = None
    phone: str | None = None
    telegram: str | None = None
    personal_data_consent_accepted_at: datetime | None = None
    personal_data_consent_version: int | None = None
    company_industry: str | None = None
    company_context: str | None = None
    profile_metadata: dict | None = None
    raw_input: dict | None = None
    normalized_input: dict | None = None
    role_interpretation: dict | None = None
    user_work_context: dict | None = None
    role_limits: dict | None = None
    role_vocabulary: dict | None = None
    domain_profile: dict | None = None
    role_skill_profile: dict | None = None
    adaptation_rules_for_cases: dict | None = None
    user_domain: str | None = None
    user_processes: list[str] | None = None
    user_tasks: list[str] | None = None
    user_stakeholders: list[str] | None = None
    user_risks: list[str] | None = None
    user_constraints: list[str] | None = None
    user_artifacts: list[str] | None = None
    user_systems: list[str] | None = None
    user_success_metrics: list[str] | None = None
    data_quality_notes: list[str] | None = None
    domain_resolution_status: str | None = None
    domain_confidence: float | None = None
    profile_quality: dict | None = None
    profile_build_instruction_code: str | None = None
    profile_build_summary: str | None = None
    profile_build_trace: dict | None = None
    avatar_data_url: str | None = None


class CheckOrCreateUserRequest(BaseModel):
    phone: str
    name: str | None = None
    surname: str | None = None

    @field_validator("phone", mode="before")
    @classmethod
    def normalize_phone(cls, value: object) -> str:
        if value is None:
            return ""
        digits = "".join(symbol for symbol in str(value) if symbol.isdigit())
        return digits

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        if not value:
            raise ValueError("Введите номер телефона")
        if len(value) < 10:
            raise ValueError("Введите телефон в полном формате")
        return value


class OrganizationInvitationPublicResponse(BaseModel):
    organization_id: int
    organization_name: str
    invitation_intro: str | None = None
    expires_at: datetime | None = None
    recipient_email: str | None = None
    personal: bool = False
    auth_mode: str | None = None

    @field_serializer('expires_at', when_used='json')
    def serialize_expires_at(self, value: datetime | None) -> str | None:
        return _utc_invitation_expiry(value)


class AuthEmailRequest(BaseModel):
    email: str
    organization_invitation_token: str | None = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        cleaned = str(value or "").strip().lower()
        if not cleaned or "@" not in cleaned:
            raise ValueError("Введите корректный email.")
        local, _, domain = cleaned.partition("@")
        if not local or not domain or "." not in domain:
            raise ValueError("Введите корректный email.")
        return cleaned


class AuthEmailRequestResponse(BaseModel):
    ok: bool = True
    message: str
    email: str
    expires_in_seconds: int
    dev_mode: bool = False
    delivery_method: str = "email"
    auth_mode: str = "magic_link"
    dev_magic_token: str | None = None
    organization: OrganizationInvitationPublicResponse | None = None
    server_time: datetime | None = None
    next_request_at: datetime | None = None
    retry_after_seconds: int | None = None


class AuthEmailVerifyRequest(BaseModel):
    token: str

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("Введите код или вставьте ссылку для входа.")
        return cleaned


class AuthPasswordLoginRequest(BaseModel):
    email: str
    password: str
    organization_invitation_token: str | None = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        cleaned = str(value or "").strip().lower()
        if not cleaned or "@" not in cleaned:
            raise ValueError("Введите корректный email.")
        local, _, domain = cleaned.partition("@")
        if not local or not domain or "." not in domain:
            raise ValueError("Введите корректный email.")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        cleaned = str(value or "")
        if not cleaned:
            raise ValueError("Введите пароль.")
        return cleaned


class AuthPasswordRegisterRequest(AuthPasswordLoginRequest):
    password_confirm: str
    verification_token: str | None = None

    @field_validator("password_confirm")
    @classmethod
    def validate_password_confirm(cls, value: str) -> str:
        cleaned = str(value or "")
        if not cleaned:
            raise ValueError("Подтвердите пароль.")
        return cleaned


class AuthPasswordForgotRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        cleaned = str(value or "").strip().lower()
        if not cleaned or "@" not in cleaned:
            raise ValueError("Введите корректный email.")
        return cleaned


class AuthPasswordResetRequest(BaseModel):
    token: str
    password: str
    password_confirm: str


class AuthActionResponse(BaseModel):
    ok: bool = True
    message: str
    email: str | None = None
    auth_mode: str | None = None
    dev_action_token: str | None = None
    organization: OrganizationInvitationPublicResponse | None = None
    server_time: datetime | None = None
    next_request_at: datetime | None = None
    retry_after_seconds: int | None = None


class OrganizationInvitationCreateRequest(BaseModel):
    expires_in_days: int = Field(default=30, ge=1, le=365)


class OrganizationInvitationAdminResponse(OrganizationInvitationPublicResponse):
    invitation_id: int
    invitation_url: str
    token: str


class PersonalInvitationRequest(BaseModel):
    emails: list[str] = Field(min_length=1, max_length=500)
    assignment_ref: str = Field(default="competencies_4k", min_length=1, max_length=200)
    operation_id: str | None = Field(default=None, min_length=8, max_length=200)


class PersonalInvitationResultItem(BaseModel):
    email: str
    status: str
    invitation_id: int | None = None
    expires_at: datetime | None = None
    error: str | None = None
    delivery_status: str | None = None
    link_status: str | None = None
    outcome: str | None = None
    reason_code: str | None = None
    reason_params: dict[str, int | list[str]] = Field(default_factory=dict)
    next_action: str | None = None
    failure_stage: str | None = None
    operation_id: str | None = None
    replayed: bool = False
    created_at: datetime | None = None

    @field_serializer('expires_at', 'created_at', when_used='json')
    def serialize_expires_at(self, value: datetime | None) -> str | None:
        return _utc_invitation_expiry(value)


class PersonalInvitationBatchResponse(BaseModel):
    items: list[PersonalInvitationResultItem]


class AssessmentAssignmentRequest(BaseModel):
    user_ids: list[int] = Field(min_length=1, max_length=500)
    assignment_ref: str = Field(min_length=1, max_length=200)
    operation_id: str = Field(min_length=8, max_length=200)
    program_definition_id: int | None = Field(default=None, gt=0)
    assessment_configuration_id: int | None = Field(default=None, gt=0)
    role_profile_version_id: int | None = Field(default=None, gt=0)
    situation_review_mode: ReviewMode | None = None

    @model_validator(mode='after')
    def source_pair(self):
        if self.assessment_configuration_id is not None and self.role_profile_version_id is None:
            raise ValueError('Техническую конфигурацию нельзя выбирать без допустимой роли программы.')
        return self


class AssessmentAssignmentResultItem(BaseModel):
    user_id: int
    status: str
    assignment_id: int | None = None
    error: str | None = None
    reason_code: str | None = None


class AssessmentAssignmentBatchResponse(BaseModel):
    items: list[AssessmentAssignmentResultItem]


class AssessmentAssignmentCancelRequest(BaseModel):
    operation_id: str = Field(min_length=8, max_length=200)


class AssessmentAssignmentCancelResponse(BaseModel):
    assignment_id: int
    organization_id: int
    recipient_user_id: int
    assignment_ref: str
    status: str
    operation_id: str
    cancelled_at: datetime


class AgentReply(BaseModel):
    dashboard: UserDashboard | None = None
    session_id: str
    message: str
    stage: str
    completed: bool
    blocked: bool = False
    consent_title: str | None = None
    consent_text: str | None = None
    action_options: list[dict[str, str]] | None = None
    user: UserResponse | None = None
    detected_role_id: int | None = None
    detected_role_code: str | None = None
    detected_role_name: str | None = None
    detected_role_confidence: float | None = None
    detected_role_rationale: str | None = None
    assessment_session_code: str | None = None
    assessment_case_title: str | None = None
    assessment_case_number: int | None = None
    assessment_total_cases: int | None = None
    role_options: list[dict[str, str | int]] | None = None


class RoleProfileSelectionRequest(BaseModel):
    version_id: int


class OrganizationRoleProfileDraftRequest(BaseModel):
    definition: dict
    provenance: dict
    base_role_version_id: int | None = None


class AssessmentCard(BaseModel):
    code: str
    title: str
    description: str
    progress_percent: int
    completed_cases: int
    total_cases: int
    status_label: str
    button_label: str


class AvailableAssessment(BaseModel):
    code: str
    title: str
    description: str
    duration_minutes: int
    status: str


class AssessmentReport(BaseModel):
    title: str
    summary: str
    badge: str
    format_label: str
    sequence_number: int | None = None
    report_at: datetime | None = None
    expert_comment: str | None = None


class ParticipantAssessmentRules(BaseModel):
    time_budget_seconds: int | None = None
    calendar_window_seconds: int | None = None
    participant_notice: str | None = None


class ParticipantAdminContact(BaseModel):
    organization_name: str
    name: str | None = None
    email: str


class ParticipantAssessmentCard(BaseModel):
    program_definition_id: int | None = None
    program_version: str | None = None
    assessment_id: str | None = None
    assignment_id: int | None = None
    runtime_kind: str | None = None
    presented_cases: int | None = None
    closed_cases: int | None = None
    elapsed_seconds: int | None = None
    remaining_seconds: int | None = None
    close_reason: str | None = None
    preparation: dict | None = None
    cycle_id: str | None = None
    title: str
    organization_name: str | None = None
    status: str
    status_label: str
    description: str
    action: str | None = None
    button_label: str | None = None
    completed_cases: int | None = None
    total_cases: int | None = None
    # Additive, scoped to this Cycle's saved plan revision; never inferred from completed.
    planned_total: int | None = Field(default=None, ge=1)
    completed_positions: int | None = Field(default=None, ge=0)
    rules: ParticipantAssessmentRules | None = None
    current_position_no: int | None = Field(default=None, ge=1)
    last_completed_position_no: int | None = Field(default=None, ge=1)
    plan_revision_id: str | None = None
    journey_state: str | None = None
    between_situations: bool = False
    calendar_deadline: datetime | None = None
    report_id: str | None = None
    results_revision_id: str | None = None
    result_summary: dict | None = None
    processing_stage: str | None = None
    failure_stage: str | None = None
    closed_at: datetime | None = None


class AdminMetricCard(BaseModel):
    label: str
    value: str
    delta: str | None = None


class AdminInsightCard(BaseModel):
    title: str
    description: str


class PromptLabPromptVersion(BaseModel):
    id: int
    name: str
    prompt_text: str
    created_by: str | None = None
    created_at: datetime


class PromptLabUserOption(BaseModel):
    id: int
    full_name: str | None = None
    phone: str | None = None
    role_id: int | None = None
    role_name: str | None = None
    position: str | None = None
    duties: str | None = None
    company_industry: str | None = None
    user_profile: dict | None = None


class PromptLabCaseOption(BaseModel):
    case_id_code: str
    title: str
    type_code: str | None = None
    interactivity_mode: str | None = None
    is_dialog_case: bool = False
    role_names: list[str] = []


class PromptLabCaseRunSummary(BaseModel):
    id: int
    prompt_id: int | None = None
    prompt_name: str | None = None
    user_id: int
    user_name: str | None = None
    case_id_code: str
    case_title: str
    created_by: str | None = None
    created_at: datetime


class PromptLabDashboard(BaseModel):
    prompts: list[PromptLabPromptVersion]
    users: list[PromptLabUserOption]
    cases: list[PromptLabCaseOption]
    role_options: list[dict[str, str | int]]
    recent_runs: list[PromptLabCaseRunSummary]
    production_prompt_text: str | None = None
    production_prompt_name: str | None = None
    production_instruction_code: str | None = None
    production_instruction_version: int | None = None
    interviewer_prompt_text: str | None = None
    interviewer_prompt_name: str | None = None
    interviewer_prompt_code: str | None = None
    interviewer_prompt_version: int | None = None


class PromptLabPromptCreateRequest(BaseModel):
    name: str
    prompt_text: str


class PromptLabCaseRunRequest(BaseModel):
    user_id: int
    case_id_code: str | None = None
    case_id_codes: list[str] = Field(default_factory=list)
    prompt_source: str = "custom"
    prompt_id: int | None = None
    prompt_name: str | None = None
    prompt_text: str | None = None
    full_name: str | None = None
    role_id: int | None = None
    position: str | None = None
    duties: str | None = None
    company_industry: str | None = None
    user_profile: dict | None = None


class PromptLabCaseRunResponse(BaseModel):
    id: int
    prompt: PromptLabPromptVersion | None = None
    user: dict
    case: dict
    total_cases: int | None = None
    case_items: list[dict] = Field(default_factory=list)
    base_context: str
    base_task: str
    case_specificity: dict
    personalization_map: dict
    personalized_context: str
    personalized_task: str
    system_personalized_context: str | None = None
    system_personalized_task: str | None = None
    opening_message: str
    system_prompt: str
    methodical_context: dict
    case_quality: dict = Field(default_factory=dict)
    created_at: datetime


class PromptLabSystemCasePreviewResponse(BaseModel):
    user: dict
    case: dict
    base_context: str
    base_task: str
    system_personalized_context: str | None = None
    system_personalized_task: str | None = None


class PromptLabDialoguePreviewRequest(BaseModel):
    user_id: int
    case_id_code: str
    case_generation_prompt_text: str | None = None


class PromptLabDialoguePreviewResponse(BaseModel):
    user: dict
    case: dict
    personalized_context: str
    personalized_task: str
    case_generation_prompt_text: str | None = None
    opening_message: str
    counterpart_opening_message: str | None = None
    is_dialog_case: bool = False
    system_prompt: str
    interviewer_prompt_text: str | None = None
    interviewer_prompt_name: str | None = None
    interviewer_prompt_code: str | None = None
    interviewer_prompt_version: int | None = None
    methodical_context: dict = Field(default_factory=dict)


class PromptLabDialogueTurnRequest(BaseModel):
    system_prompt: str
    case_title: str
    case_skills: list[str] = Field(default_factory=list)
    methodical_context: dict = Field(default_factory=dict)
    dialogue: list[dict] = Field(default_factory=list)
    interviewer_prompt_text: str | None = None
    user_message: str


class PromptLabDialogueTurnResponse(BaseModel):
    assistant_message: str
    case_completed: bool = False
    stop_reason: str | None = None


class M5PrepareSituationRequest(BaseModel):
    case_id: str
    case_version: str
    personalized_profile_id: int
    substitutions: list[dict] = Field(default_factory=list)


class M5LabRuntimeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    case_id: str = Field(pattern=r"^CASE-TDISC-0[1-5]$")
    case_version: str = "v0.1"
    personalized_profile_id: int
    substitutions: list[dict] = Field(default_factory=list)


class M5TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str
    turn_id: UUID
    content: str = Field(min_length=1, max_length=10000)


class M5QATurnRequest(M5TurnRequest):
    controlled_outcomes: dict[str, Literal["TRUE", "FALSE", "UNKNOWN", "ERROR"]] | None = None
    controlled_character_responses: dict[str, str] | None = None


class M5TransitionRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=200)
    action: Literal["pause", "resume", "scenario_end", "terminate", "close"]
    reason: str = Field(min_length=1, max_length=1000)


class M5ModelCheckRequest(BaseModel):
    scheme: dict
    initiated_by: Literal["assessee", "sergey"]
    scheme_authored_by: Literal["assessee", "sergey"]
    turn_id: UUID | None = None


class M5TechnicalC45Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    indicator_id: str = Field(pattern=r"^K[1-4]\.I\d{2}$")
    mode: Literal["interim", "final"] = "final"


class M5QAEvidenceRequest(BaseModel):
    trajectory: str = Field(min_length=1, max_length=200)
    expected: dict
    actual: dict
    defects: list[dict] = Field(default_factory=list)


class AdminMethodologyBranchItem(BaseModel):
    role_name: str
    case_count: int
    ready_case_count: int
    skill_coverage_percent: int
    competency_coverage_percent: int


class AdminMethodologyCoverageRow(BaseModel):
    competency_name: str
    linear_value: int
    manager_value: int
    leader_value: int


class AdminMethodologySkillGapItem(BaseModel):
    role_name: str
    skill_name: str
    competency_name: str
    ready_case_count: int
    severity: str


class AdminMethodologySinglePointSkillItem(BaseModel):
    skill_name: str
    competency_name: str
    role_names: list[str]
    type_codes: list[str]
    ready_case_count: int


class AdminMethodologyCaseQualityItem(BaseModel):
    case_id_code: str
    title: str
    type_code: str
    assessments_count: int
    avg_red_flag_count: float
    avg_missing_blocks_count: float
    avg_block_coverage_percent: float | None = None
    low_level_rate_percent: int
    issue_label: str


class AdminMethodologyPassportItem(BaseModel):
    type_code: str
    type_name: str
    artifact_name: str
    status: str
    ready_cases_count: int
    required_blocks_count: int
    red_flags_count: int
    roles: list[str]
    interactivity_mode: str | None = None
    recommended_answer_length: str | None = None
    selection_tags: list[str] = []


class AdminMethodologyCaseItem(BaseModel):
    case_id_code: str
    title: str
    type_code: str
    status: str
    difficulty_level: str
    estimated_time_min: int | None = None
    roles: list[str]
    skills: list[str]
    stakeholders_text: str | None = None
    interactivity_mode: str | None = None
    recommended_answer_length: str | None = None
    expected_artifact: str | None = None
    selection_tags: list[str] = []
    qa_ready: bool
    passed_checks: int
    total_checks: int
    qa_blockers: list[str]


class AdminMethodologyChecklistItem(BaseModel):
    code: str
    name: str
    passed: bool
    comment: str | None = None


class AdminMethodologySkillSignalItem(BaseModel):
    skill_name: str
    competency_name: str
    related_response_block_code: str | None = None
    evidence_description: str
    expected_signal: str | None = None


class AdminMethodologyRoleOption(BaseModel):
    id: int
    code: str
    name: str


class AdminMethodologySkillOption(BaseModel):
    id: int
    skill_code: str
    skill_name: str
    competency_name: str | None = None


class AdminMethodologyPersonalizationOption(BaseModel):
    field_code: str
    field_name: str
    description: str | None = None
    source_type: str
    is_required: bool = False


class AdminMethodologyPersonalizationValueItem(BaseModel):
    field_code: str
    field_label: str
    field_value_template: str | None = None
    description: str | None = None
    source_type: str
    is_required: bool = False
    display_order: int = 1


class AdminMethodologyChangeLogItem(BaseModel):
    changed_at: datetime
    changed_by: str
    entity_scope: str
    action: str
    summary: str


class AdminMethodologyCaseDetailResponse(BaseModel):
    case_id_code: str
    title: str
    case_registry_version: int
    case_text_version: int
    case_type_passport_version: int
    required_blocks_version: int
    red_flags_version: int
    skill_evidence_version: int
    difficulty_modifiers_version: int
    personalization_fields_version: int
    type_code: str
    type_name: str
    artifact_name: str
    artifact_description: str | None = None
    stakeholders_text: str | None = None
    interactivity_mode: str | None = None
    recommended_answer_length: str | None = None
    selection_tags: list[str] = []
    role_personalization_rules: str | None = None
    format_control_rules: str | None = None
    scoring_aggregation_rules: str | None = None
    bad_case_risks: str | None = None
    generation_notes: str | None = None
    passport_status: str
    case_status: str
    case_text_status: str
    status: str
    difficulty_level: str
    estimated_time_min: int | None = None
    roles: list[str]
    skills: list[str]
    intro_context: str | None = None
    facts_data: str | None = None
    participants_roles: str | None = None
    trigger_event: str | None = None
    trigger_details: str | None = None
    task_for_user: str | None = None
    expected_artifact: str | None = None
    answer_structure_hint: str | None = None
    constraints_text: str | None = None
    dialog_turns_hint: str | None = None
    stakes_text: str | None = None
    personalization_variables: str | None = None
    personalization_options_text: str | None = None
    difficulty_toggles: str | None = None
    evaluation_notes: str | None = None
    author_name: str | None = None
    reviewer_name: str | None = None
    methodologist_comment: str | None = None
    personalization_fields: list[str]
    required_blocks: list[str]
    red_flags: list[str]
    qa_blockers: list[str]
    quality_checks: list[AdminMethodologyChecklistItem]
    skill_signals: list[AdminMethodologySkillSignalItem]
    selected_role_ids: list[int]
    selected_skill_ids: list[int]
    role_options: list[AdminMethodologyRoleOption]
    skill_options: list[AdminMethodologySkillOption]
    personalization_options: list[AdminMethodologyPersonalizationOption]
    personalization_items: list[AdminMethodologyPersonalizationValueItem]
    change_log: list[AdminMethodologyChangeLogItem]


class AdminMethodologyCaseUpdateRequest(BaseModel):
    title: str
    difficulty_level: str
    passport_status: str = "draft"
    case_status: str = "draft"
    case_text_status: str = "draft"
    estimated_time_min: int | None = None
    stakeholders_text: str | None = None
    interactivity_mode: str | None = None
    recommended_answer_length: str | None = None
    selection_tags: list[str] = []
    role_personalization_rules: str | None = None
    format_control_rules: str | None = None
    scoring_aggregation_rules: str | None = None
    bad_case_risks: str | None = None
    generation_notes: str | None = None
    intro_context: str | None = None
    facts_data: str | None = None
    participants_roles: str | None = None
    trigger_event: str | None = None
    trigger_details: str | None = None
    task_for_user: str | None = None
    expected_artifact: str | None = None
    answer_structure_hint: str | None = None
    constraints_text: str | None = None
    dialog_turns_hint: str | None = None
    stakes_text: str | None = None
    personalization_items: list[AdminMethodologyPersonalizationValueItem] = []
    personalization_options_text: str | None = None
    difficulty_toggles: str | None = None
    evaluation_notes: str | None = None
    author_name: str | None = None
    reviewer_name: str | None = None
    methodologist_comment: str | None = None
    role_ids: list[int]
    skill_ids: list[int]


class AdminMethodologyResponse(BaseModel):
    title: str
    subtitle: str
    metrics: list[AdminMetricCard]
    branches: list[AdminMethodologyBranchItem]
    coverage: list[AdminMethodologyCoverageRow]
    skill_gaps: list[AdminMethodologySkillGapItem]
    single_point_skills: list[AdminMethodologySinglePointSkillItem]
    case_quality_hotspots: list[AdminMethodologyCaseQualityItem]
    passports: list[AdminMethodologyPassportItem]
    cases: list[AdminMethodologyCaseItem]


class AdminDashboard(BaseModel):
    title: str
    subtitle: str
    is_superadmin: bool = False
    metrics: list[AdminMetricCard]
    competency_average: list[dict[str, str | int | float]]
    insights: list[AdminInsightCard]
    activity_points: list[int]
    activity_labels: list[str]
    activity_axis_max: int
    activity_period_key: str
    activity_period_label: str


class AdminShadowComparisonMetrics(BaseModel):
    run_count: int
    completed_count: int
    failed_count: int
    compared_skill_count: int
    exact_level_match_count: int
    exact_level_match_percent: float | None = None


class AdminShadowComparisonGroup(AdminShadowComparisonMetrics):
    competency_code: str
    official_agent_code: str
    official_agent_version: int
    shadow_agent_code: str
    shadow_agent_version: int
    first_completed_at: datetime | None = None
    last_completed_at: datetime | None = None


class AdminShadowComparisonResponse(BaseModel):
    totals: AdminShadowComparisonMetrics
    groups: list[AdminShadowComparisonGroup]


class AdminShadowBatchRequest(BaseModel):
    dry_run: bool = True
    max_competency_runs: int = Field(default=1, ge=1, le=4)
    confirm_paid_calls: bool = False


class AdminShadowBatchTarget(BaseModel):
    session_id: int
    competency_code: str


class AdminShadowBatchResponse(BaseModel):
    dry_run: bool
    planned_competency_runs: int
    maximum_llm_attempts: int
    completed_runs: int
    failed_runs: int
    targets: list[AdminShadowBatchTarget]


class AdminRegressionTestStep(BaseModel):
    name: str
    status: str
    message: str


class AdminRegressionTestRunResponse(BaseModel):
    status: str
    title: str
    summary: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_seconds: float
    organization_id: int | None = None
    user_ids: list[int] = Field(default_factory=list)
    session_ids: list[int] = Field(default_factory=list)
    steps: list[AdminRegressionTestStep] = Field(default_factory=list)


class AdminRegressionTestStatusResponse(BaseModel):
    title: str
    subtitle: str
    last_run: AdminRegressionTestRunResponse | None = None
    cleanup_hint: str


class AdminOrganizationAdminItem(BaseModel):
    user_id: int
    email: str
    is_participant: bool
    full_name: str | None = None
    participant_full_name: str | None = None
    participant_position: str | None = None


class AdminOrganizationMemberItem(BaseModel):
    user_id: int
    issue_count: int = 0
    email: str
    full_name: str | None = None
    role: str = "member"
    has_password: bool = False
    job_description: str | None = None
    raw_position: str | None = None
    raw_duties: str | None = None
    assessment_preparation_status: str | None = None
    assessment_preparation_operation_id: str | None = None
    assessment_prepared: bool = False
    assessment_profile_ready: bool = False
    acquaintance_status: str = "not_started"
    invitation_id: int | None = None
    invitation_status: str = "not_sent"
    admission_status: str = "admitted"
    registration_status: str = "pending"
    invitation_delivery_status: str = "not_sent"
    invitation_reason: dict = Field(default_factory=dict)
    invitation_operation_id: str | None = None
    invitation_assignment_ref: str | None = None
    invitation_link_status: str = "not_created"
    invitation_expires_at: datetime | None = None
    invitation_created_at: datetime | None = None
    invitation_used_at: datetime | None = None
    invitation_revoked_at: datetime | None = None
    assessment_assignments: list[str] = Field(default_factory=list)
    assessment_stages: dict[str, dict] = Field(default_factory=dict)
    assessment_history: list[dict] = Field(default_factory=list)

    @field_serializer('invitation_expires_at', 'invitation_created_at', 'invitation_used_at', 'invitation_revoked_at', when_used='json')
    def serialize_invitation_expires_at(self, value: datetime | None) -> str | None:
        return _utc_invitation_expiry(value)


class AdminOrganizationItem(BaseModel):
    id: int
    code: str
    name: str
    is_active: bool = True
    profile: str | None = None
    founded_year: int | None = None
    employee_count: int | None = None
    industry: str | None = None
    website: str | None = None
    headquarters: str | None = None
    notes: str | None = None
    invitation_intro: str | None = None
    domains: list[str] = Field(default_factory=list)
    admins: list[AdminOrganizationAdminItem] = Field(default_factory=list)
    members: list[AdminOrganizationMemberItem] = Field(default_factory=list)
    members_count: int = 0
    reports_count: int = 0
    assessment_preparation_batch_id: str | None = None
    assessment_program: dict | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AdminOrganizationsResponse(BaseModel):
    title: str
    subtitle: str
    is_superadmin: bool = False
    physical_purge_available: bool = False
    purge_preview_available: bool = False
    assessment_programs: list[dict] = Field(default_factory=list)
    items: list[AdminOrganizationItem]


class AdminOrganizationCreateRequest(BaseModel):
    code: str
    name: str


class AdminOrganizationUpdateRequest(BaseModel):
    code: str | None = None
    name: str | None = None
    profile: str | None = None
    founded_year: int | None = None
    employee_count: int | None = None
    industry: str | None = None
    website: str | None = None
    headquarters: str | None = None
    notes: str | None = None
    invitation_intro: str | None = None


class AdminOrganizationPurgeRequest(BaseModel):
    confirmation_code: str | None = Field(default=None, min_length=1, max_length=80)
    preview_fingerprint: str = Field(min_length=64, max_length=64)
    operation_id: str = Field(min_length=8, max_length=200)
    acknowledge_irreversible: bool = False


class AdminAccountPurgeRequest(BaseModel):
    confirmation_email: str = Field(min_length=3, max_length=320)
    preview_fingerprint: str = Field(min_length=64, max_length=64)
    operation_id: str = Field(min_length=8, max_length=200)
    acknowledge_irreversible: bool = False


class AdminOrganizationProgramConnectionRequest(BaseModel):
    program_definition_id: int = Field(gt=0)
    operation_id: str = Field(min_length=8, max_length=200)


class AdminOrganizationDomainRequest(BaseModel):
    domain: str


class AdminOrganizationAdminRequest(BaseModel):
    email: str
    full_name: str | None = None


class AdminOrganizationMissingParticipantDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, max_length=200)
    role_description: str | None = Field(default=None, max_length=300)


class AdminOrganizationSelfParticipationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    self_participation: Literal[True]
    email: str
    missing_details: AdminOrganizationMissingParticipantDetails | None = None

    @field_validator("self_participation", mode="before")
    @classmethod
    def require_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Подтвердите добавление себя в участники.")
        return value


class AdminOrganizationMemberRequest(BaseModel):
    email: str
    full_name: str = Field(min_length=1, max_length=200)
    role_description: str | None = Field(default=None, max_length=300)
    job_instructions: str | None = None

    @model_validator(mode="before")
    @classmethod
    def ordinary_member_fields(cls, value: Any) -> Any:
        if isinstance(value, dict) and ("self_participation" in value or "missing_details" in value):
            raise ValueError("Используйте поля подтверждения добавления себя в участники.")
        return value

    @field_validator("full_name")
    @classmethod
    def required_text(cls, value: str) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ValueError("Поле обязательно для административного добавления участника.")
        return normalized


class AdminOrganizationTransferRequest(BaseModel):
    expected_source_organization_id: int
    target_organization_id: int
    target_role: Literal["member", "admin"] = "member"
    operation_id: str = Field(min_length=8, max_length=200)


class AdminOrganizationMembersImportRequest(BaseModel):
    csv_text: str


class AdminOrganizationImportResult(BaseModel):
    imported_count: int = 0
    skipped_count: int = 0
    errors: list[str] = Field(default_factory=list)
    organizations: AdminOrganizationsResponse


class QuestionnairePreviewRequest(BaseModel):
    assignment_ref: str = Field(min_length=1, max_length=200)
    template_variant: Literal["corporate"] = "corporate"
    template_version: str = "0.2"
    channel: Literal["csv", "product_form", "external_form"] = "csv"
    csv_text: str | None = None
    answers: dict = Field(default_factory=dict)
    source_author: str | None = Field(default=None, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=200)


class QuestionnaireConfirmRequest(BaseModel):
    pass


class UserDashboard(BaseModel):
    personalized_profile_id: int | None = None
    profile_readiness: str = "not_ready"
    greeting_name: str
    active_assessment: AssessmentCard
    available_assessments: list[AvailableAssessment]
    reports_total: int = 0
    reports: list[AssessmentReport]
    current_assessments: list[ParticipantAssessmentCard] = Field(default_factory=list)
    completed_assessments: list[ParticipantAssessmentCard] = Field(default_factory=list)
    administrator_contact: ParticipantAdminContact | None = None


class CheckOrCreateUserResponse(BaseModel):
    exists: bool
    message: str
    user: UserResponse | None = None
    requires_user_data: bool = False
    agent: AgentReply | None = None
    dashboard: UserDashboard | None = None
    is_admin: bool = False
    admin_dashboard: AdminDashboard | None = None
    organization: OrganizationInvitationPublicResponse | None = None


class SessionCaseStructuredAnalysisResponse(BaseModel):
    id: int
    session_id: int
    user_id: int
    session_case_id: int
    case_registry_id: int | None = None
    case_id_code: str | None = None
    case_title: str | None = None
    skill_id: int
    skill_code: str | None = None
    skill_name: str
    competency_name: str
    expected_artifact_code: str | None = None
    expected_artifact_name: str | None = None
    detected_artifact_parts: str | None = None
    missing_artifact_parts: str | None = None
    artifact_compliance_percent: int | None = None
    structural_elements: str | None = None
    detected_required_blocks: str | None = None
    missing_required_blocks: str | None = None
    block_coverage_percent: int | None = None
    red_flags: str | None = None
    found_evidence: str | None = None
    detected_signals: str | None = None
    evidence_excerpt: str | None = None
    source_message_count: int
    analyzed_at: datetime
    updated_at: datetime
    requires_user_data: bool = False
    agent: AgentReply
    dashboard: UserDashboard | None = None
    is_admin: bool = False
    admin_dashboard: AdminDashboard | None = None


class AgentMessageRequest(BaseModel):
    session_id: str
    message: str


class PersonalizedProfileSelection(BaseModel):
    organization_context_version_id: int = Field(gt=0)
    role_profile_version_id: int = Field(gt=0)
    assessment_configuration_id: int = Field(gt=0)


class AgentProfileConfirmRequest(BaseModel):
    personalized_profile: PersonalizedProfileSelection | None = None
    session_id: str
    full_name: str
    email: str
    telegram: str | None = None
    position: str = ""
    duties: str = ""
    role_id: int | None = None
    company_industry: str = ""
    consent_accepted: bool = False

    @field_validator("session_id", "full_name", "email", mode="before")
    @classmethod
    def normalize_required_text(cls, value: object) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ValueError("Заполните обязательные поля профиля.")
        return normalized

    @field_validator("email")
    @classmethod
    def validate_profile_email(cls, value: str) -> str:
        local, separator, domain = value.partition("@")
        if not separator or not local or "." not in domain:
            raise ValueError("Введите корректный email.")
        return value


class AssessmentStartResponse(BaseModel):
    session_code: str
    session_id: int
    session_case_id: int | None = None
    case_title: str | None = None
    case_number: int
    total_cases: int
    message: str
    assessment_completed: bool
    case_completed: bool
    case_time_limit_minutes: int | None = None
    planned_case_duration_minutes: int | None = None
    case_started_at: datetime | None = None
    case_time_remaining_seconds: int | None = None
    time_expired: bool = False
    history_match_case: bool = False
    history_match_case_text: bool = False
    history_match_type: bool = False
    history_last_used_at: datetime | None = None
    history_use_count: int = 0
    history_flag: str | None = None
    history_is_new: bool = False
    is_dialog_case: bool = False
    pending_auto_finish: bool = False
    auto_finish_delay_ms: int | None = None


class AssessmentPreparationEnqueueResponse(BaseModel):
    operation_id: str
    status: str
    attempts: int = 0
    created_at: datetime


class AssessmentPreparationStatusResponse(BaseModel):
    operation_id: str
    user_id: int
    status: str
    attempts: int
    max_attempts: int
    result: AssessmentStartResponse | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class AssessmentPreparationBatchEnqueueResponse(BaseModel):
    batch_id: str
    organization_id: int
    total_participants: int
    queued_participants: int
    completed_participants: int
    skipped_participants: int


class AssessmentPreparationBatchParticipant(BaseModel):
    user_id: int
    full_name: str | None = None
    email: str
    status: str
    operation_id: str | None = None
    progress_title: str | None = None
    progress_message: str | None = None


class AssessmentPreparationBatchStatusResponse(BaseModel):
    batch_id: str
    organization_id: int
    status: str
    total_participants: int
    processed_participants: int
    remaining_participants: int
    completed_participants: int
    failed_participants: int
    skipped_participants: int
    current_participant: AssessmentPreparationBatchParticipant | None = None
    participants: list[AssessmentPreparationBatchParticipant] = Field(default_factory=list)


class AssessmentSessionLookupResponse(BaseModel):
    user_id: int
    session_id: int
    session_code: str


class AssessmentMessageRequest(BaseModel):
    session_code: str
    message: str


class AssessmentClientEventRequest(BaseModel):
    session_code: str
    event: str
    message_type: str | None = None
    case_number: int | None = None
    error_type: str | None = None


class AssessmentTimerControlRequest(BaseModel):
    session_code: str


class AssessmentMessageResponse(BaseModel):
    session_code: str
    session_id: int
    session_case_id: int | None = None
    case_title: str | None = None
    case_number: int
    total_cases: int
    message: str
    case_completed: bool
    assessment_completed: bool
    result_status: str | None = None
    completion_score: float | None = None
    evaluator_summary: str | None = None
    case_time_limit_minutes: int | None = None
    planned_case_duration_minutes: int | None = None
    case_started_at: datetime | None = None
    case_time_remaining_seconds: int | None = None
    time_expired: bool = False
    history_match_case: bool = False
    history_match_case_text: bool = False
    history_match_type: bool = False
    history_last_used_at: datetime | None = None
    history_use_count: int = 0
    history_flag: str | None = None
    history_is_new: bool = False
    is_dialog_case: bool = False
    pending_auto_finish: bool = False
    auto_finish_delay_ms: int | None = None
    assessment_status: str | None = None
    analysis_operation_id: str | None = None


class AssessmentAnalysisStatusResponse(BaseModel):
    operation_id: str
    session_id: int
    status: str
    session_status: str
    progress_percent: int
    current_step: str
    attempts: int
    max_attempts: int
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class SkillAssessmentResponse(BaseModel):
    id: int
    session_id: int
    user_id: int
    skill_id: int
    competency_skill_id: int | None = None
    competency_name: str | None = None
    skill_code: str | None = None
    skill_name: str
    assessed_level_code: str
    assessed_level_name: str
    rubric_match_scores: str | None = None
    structural_elements: str | None = None
    red_flags: str | None = None
    found_evidence: str | None = None
    detected_required_blocks: str | None = None
    missing_required_blocks: str | None = None
    block_coverage_percent: int | None = None
    expected_artifact_names: str | None = None
    artifact_compliance_percent: int | None = None
    rationale: str | None = None
    evidence_excerpt: str | None = None
    source_session_case_ids: str | None = None
    created_at: datetime
    updated_at: datetime


class AssessmentReportInterpretationResponse(BaseModel):
    insight_title: str
    insight_text: str
    basis_items: list[str]
    growth_areas: list[str]
    has_interpretation_signal: bool
    has_confident_strongest: bool
    response_pattern: str


class UserAssessmentHistoryItem(BaseModel):
    session_id: int
    session_code: str
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    completed_cases: int
    total_cases: int
    progress_percent: int
    overall_score_percent: int | None = None
    expert_comment: str | None = None


class M8HistoryResponse(BaseModel):
    owner_user_id: int
    cycles: list[dict[str, Any]]
    assessments_total: int
    reports_total: int
    completed_assessments: int


class UserProfileSummaryResponse(BaseModel):
    user: UserResponse
    total_assessments: int
    completed_assessments: int
    average_score_percent: int | None = None
    latest_session_id: int | None = None
    history: list[UserAssessmentHistoryItem]
    cycle_reports: list[dict[str, Any]] = Field(default_factory=list)
    cycle_history: list[dict[str, Any]] = Field(default_factory=list)
    legacy_assessments_total: int = 0


class UserProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str | None = None
    telegram: str | None = None
    avatar_data_url: str | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "@" not in value or "." not in value.split("@")[-1]:
            raise ValueError("Введите корректный email")
        return value

    @field_validator("telegram", mode="before")
    @classmethod
    def normalize_telegram(cls, value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @field_validator("avatar_data_url", mode="before")
    @classmethod
    def normalize_avatar(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None


class UserSessionRestoreResponse(BaseModel):
    authenticated: bool
    user: UserResponse | None = None
    dashboard: UserDashboard | None = None
    is_admin: bool = False
    admin_dashboard: AdminDashboard | None = None
    organization: OrganizationInvitationPublicResponse | None = None


class UserSessionBootstrapResponse(BaseModel):
    user: UserResponse
    dashboard: UserDashboard
    is_admin: bool = False
    admin_dashboard: AdminDashboard | None = None


class ProfileStateResponse(BaseModel):
    status: str
    missing_fields: list[str] = Field(default_factory=list)


class OnboardingStateUpdateRequest(BaseModel):
    status: str
    current_step: int = 0


class OnboardingStateResponse(BaseModel):
    status: str
    current_step: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None
    skipped_at: datetime | None = None
    updated_at: datetime | None = None


class AcquaintanceAnswersRequest(BaseModel):
    answers: dict[str, str]
    confirm: bool = False


class AcquaintanceConsentRequest(BaseModel):
    version: int = Field(gt=0)


class AcquaintanceIssueRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    operation_id: str | None = Field(default=None, min_length=1, max_length=200)
    assignment_id: int | None = Field(default=None, gt=0)
    questionnaire_revision_id: int | None = Field(default=None, gt=0)


class JourneyAssessmentState(BaseModel):
    status: str
    assessment_id: str | None = None
    assignment_id: int | None = None
    action: str | None = None
    session_id: int | None = None
    session_code: str | None = None
    runtime_kind: str | None = None
    cycle_id: str | None = None
    cycle_session_id: str | None = None
    assessment_situation_id: str | None = None


class UserJourneyStateResponse(BaseModel):
    profile: ProfileStateResponse
    onboarding: OnboardingStateResponse
    assessment: JourneyAssessmentState
    report_status: str
    next_action: str
    acquaintance: dict = Field(default_factory=dict)
    can_open_dashboard: bool = False


class AppVersionResponse(BaseModel):
    version: str
    public_origin: str | None = None


class OperationProgressStep(BaseModel):
    label: str
    description: str
    status: str


class OperationProgressResponse(BaseModel):
    operation_id: str
    title: str
    message: str
    status: str
    current_step_index: int
    progress_percent: int
    steps: list[OperationProgressStep]


class AssessmentDefinitionVersionResponse(BaseModel):
    id: int
    code: str | None = None
    name: str | None = None
    version: int
    status: str
    description: str | None = None
    definition_json: dict
    checksum: str
    created_at: datetime
    published_at: datetime | None = None


class AssessmentDefinitionCloneRequest(BaseModel):
    description: str | None = None


class AssessmentDefinitionCreateRequest(BaseModel):
    code: str
    name: str
    description: str | None = None
    definition: dict
    comment: str | None = None


class AssessmentDefinitionUpdateRequest(BaseModel):
    definition: dict
    description: str | None = None
    comment: str | None = None


class AssessmentDefinitionTransitionRequest(BaseModel):
    comment: str | None = None


class AssessmentConfigurationCreateRequest(BaseModel):
    code: str
    name: str
    methodology_version_id: int
    scenario_version_id: int
    catalog_version_id: int | None = None
    comment: str | None = None


class AssessmentConfigurationPublishRequest(BaseModel):
    make_default: bool = False
    comment: str | None = None


class AssessmentConfigurationResponse(BaseModel):
    id: int
    code: str
    name: str
    methodology_version_id: int
    scenario_version_id: int
    catalog_version_id: int | None = None
    status: str
    is_default: bool
    prompt_bundle_checksum: str | None = None
    created_at: datetime
    published_at: datetime | None = None


class M5CatalogPlanRequest(BaseModel):
    package_db_id: int
    case_version_ids: list[int] = Field(default_factory=list)
    usage_scope: Literal["assessment", "qa"] = "assessment"
    organization_id: int | None = None


class M5CatalogPublishRequest(M5CatalogPlanRequest):
    catalog_id: str
    catalog_version: str
    decision_basis: str
    idempotency_key: str


class M10ProcessingRecoveryRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=200)
    expected_pipeline_revision: int | None = Field(default=None, ge=1)


class PlatformRoleAssignmentRequest(BaseModel):
    user_id: int
    role_code: str
    organization_id: int | None = None

# Resolve the reply/dashboard forward reference after both models are defined.
AgentReply.model_rebuild()
