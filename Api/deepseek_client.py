from __future__ import annotations

import ast

import json

import logging

import re

import zlib

from dataclasses import dataclass

from typing import Any

import psycopg

from psycopg.rows import dict_row

from Api.case_text_cleanup import cleanup_case_list, cleanup_case_text, join_case_list

from Api.config import settings

from Api.database import get_active_interviewer_prompt, get_connection

from Api.llm.deepseek_gateway import DeepSeekGateway

from Api.assessment_prompt_resolver import prompt_resolver

logger = logging.getLogger("agent4k.deepseek")

@dataclass(slots=True)
class DeepSeekRoleDecision:
    role_code: str
    confidence: float
    rationale: str

class DeepSeekClient:
    def __init__(self) -> None:
        self.gateway=DeepSeekGateway()
        self._domain_catalog_cache={}
        self._company_industry_cache={}

    @property
    def api_keys(self) -> list[str]:
        return self.gateway.api_keys

    @api_keys.setter
    def api_keys(self, value: list[str]) -> None:
        self.gateway.api_keys = list(value)

    @property
    def api_key(self) -> str:
        return self.api_keys[0] if self.api_keys else ""

    @property
    def base_url(self) -> str:
        return self.gateway.base_url

    @property
    def model(self) -> str:
        return self.gateway.model

    @property
    def _request_slots(self):
        return self.gateway.request_slots

    @_request_slots.setter
    def _request_slots(self, value) -> None:
        self.gateway.request_slots = value

    @property
    def enabled(self) -> bool:
        return bool(self.api_keys)

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.3,
        timeout_seconds: int = 120,
        routing_key: str | None = None,
    ) -> str:
        return self.gateway.chat(
            messages,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
            routing_key=routing_key,
        )

    def get_domain_catalog_entry(self, family_name: str | None) -> dict[str, Any] | None:
        return self._get_domain_catalog_entry(family_name)

    def merge_domain_catalog_template(
        self,
        profile: dict[str, Any],
        catalog_entry: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return self._merge_domain_catalog_template(profile, catalog_entry)

    def generate_domain_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
        role_name: str | None = None,
    ) -> dict[str, Any]:
        fallback = self._fallback_domain_profile(
            position=position,
            duties=duties,
            company_industry=company_industry,
            role_name=role_name,
        )
        fallback = self._bind_domain_catalog_entry(
            fallback,
            position=position,
            duties=duties,
            company_industry=company_industry,
        )
        detected_family = self._detect_domain_family(
            position=position,
            duties=duties,
            company_industry=company_industry,
        )
        if detected_family == "generic":
            return fallback
        if not self.enabled:
            return fallback

        prompt = (
            "Сформируй нормализованный профессиональный домен пользователя по его данным профиля. "
            "Верни только JSON без пояснений.\n"
            "Поля JSON:\n"
            "- domain_label: понятное название профессионального домена;\n"
            "- processes: массив из 3-5 типовых процессов;\n"
            "- tasks: массив из 4-6 типовых рабочих задач;\n"
            "- stakeholders: массив из 3-5 типовых участников взаимодействия;\n"
            "- systems: массив из 2-4 типовых систем, журналов или артефактов;\n"
            "- artifacts: массив из 2-4 типовых рабочих объектов/документов;\n"
            "- risks: массив из 2-4 типовых рисков;\n"
            "- constraints: массив из 2-4 типовых ограничений.\n\n"
            "Правила:\n"
            "1. Опирайся только на сферу компании, должность, обязанности и роль пользователя.\n"
            "2. Не уводи домен в другую отрасль.\n"
            "3. Не используй универсальные ИТ-примеры, если профиль явно не ИТ.\n"
            "4. Конкретика должна быть реалистичной для профессиональной среды пользователя.\n"
            "5. Если сфера узкая, выбирай наиболее вероятный реальный рабочий контур этой сферы.\n\n"
            f"Сфера компании: {company_industry or 'не указана'}\n"
            f"Должность: {position or 'не указана'}\n"
            f"Обязанности: {duties or 'не указаны'}\n"
            f"Роль: {role_name or 'не указана'}\n"
            f"Fallback-профиль: {json.dumps(fallback, ensure_ascii=False, default=str)}"
        )
        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Ты нормализуешь профессиональный домен пользователя и подбираешь отраслевую конкретику без смены сферы деятельности.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
            )
            parsed = self._parse_json(raw)
            if not isinstance(parsed, dict):
                return fallback
            normalized = self._normalize_domain_profile_with_profile(
                parsed,
                fallback,
                position=position,
                duties=duties,
                company_industry=company_industry,
            )
            return self._bind_domain_catalog_entry(
                normalized,
                position=position,
                duties=duties,
                company_industry=company_industry,
            )
        except Exception:
            return fallback

    def _get_domain_catalog_entry(self, family_name: str | None) -> dict[str, Any] | None:
        family = str(family_name or "").strip().lower()
        if not family:
            return None
        if family in self._domain_catalog_cache:
            return dict(self._domain_catalog_cache[family])
        try:
            with psycopg.connect(
                host=settings.db_host,
                port=settings.db_port,
                dbname=settings.db_name,
                user=settings.db_user,
                password=settings.db_password,
                row_factory=dict_row,
            ) as connection:
                row = connection.execute(
                    """
                    SELECT domain_code, family_name, display_name, description,
                           example_industries, typical_keywords,
                           template_processes, template_tasks, template_stakeholders,
                           template_risks, template_constraints, template_systems, template_artifacts,
                           is_active, version
                    FROM domain_catalog
                    WHERE family_name = %s
                      AND is_active = TRUE
                    LIMIT 1
                    """,
                    (family,),
                ).fetchone()
        except Exception:
            row = None
        if row is None:
            return None
        entry = dict(row)
        self._domain_catalog_cache[family] = entry
        return dict(entry)

    def _bind_domain_catalog_entry(
        self,
        profile: dict[str, Any],
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> dict[str, Any]:
        result = dict(profile or {})
        family = self._detect_domain_family(position=position, duties=duties, company_industry=company_industry)
        entry = self._get_domain_catalog_entry(family)
        candidate_id: int | None = None
        needs_candidate = family == "generic" or entry is None
        if needs_candidate:
            candidate_id = self._upsert_domain_catalog_candidate(
                raw_company_industry=company_industry,
                raw_position=position,
                raw_duties=duties,
                suggested_profile=result,
                suggested_family=family,
                resolved_domain_code=(entry.get("domain_code") if entry else None),
            )
        if not entry:
            result["domain_family"] = family
            result.setdefault("domain_code", family)
            result["domain_resolution_status"] = "candidate_pending" if candidate_id else "unresolved"
            if candidate_id:
                result["domain_candidate_id"] = candidate_id
            return result
        result = self._merge_domain_catalog_template(result, entry)
        result["domain_family"] = family
        result["domain_code"] = entry.get("domain_code") or family
        result["domain_catalog_entry"] = entry
        result.setdefault("domain_display_name", entry.get("display_name"))
        result["domain_resolution_status"] = "catalog_match" if not candidate_id else "candidate_pending"
        if candidate_id:
            result["domain_candidate_id"] = candidate_id
        return result

    def _merge_domain_catalog_template(
        self,
        profile: dict[str, Any],
        entry: dict[str, Any],
    ) -> dict[str, Any]:
        result = dict(profile or {})
        if not result.get("domain_label") and entry.get("display_name"):
            result["domain_label"] = entry["display_name"]
        template_map = {
            "processes": entry.get("template_processes"),
            "tasks": entry.get("template_tasks"),
            "stakeholders": entry.get("template_stakeholders"),
            "risks": entry.get("template_risks"),
            "constraints": entry.get("template_constraints"),
            "systems": entry.get("template_systems"),
            "artifacts": entry.get("template_artifacts"),
        }
        for field_name, template_value in template_map.items():
            normalized_template = self._normalize_string_list(template_value, fallback=[])
            current_value = self._normalize_string_list(result.get(field_name), fallback=[])
            if not current_value:
                result[field_name] = normalized_template
                continue
            merged: list[str] = []
            seen: set[str] = set()
            for item in current_value + normalized_template:
                cleaned = self._sanitize_personalization_value(str(item or ""))
                key = cleaned.lower()
                if not cleaned or key in seen:
                    continue
                seen.add(key)
                merged.append(cleaned)
            result[field_name] = merged
        return result

    def _upsert_domain_catalog_candidate(
        self,
        *,
        raw_company_industry: str | None,
        raw_position: str | None,
        raw_duties: str | None,
        suggested_profile: dict[str, Any],
        suggested_family: str,
        resolved_domain_code: str | None,
    ) -> int | None:
        try:
            with psycopg.connect(
                host=settings.db_host,
                port=settings.db_port,
                dbname=settings.db_name,
                user=settings.db_user,
                password=settings.db_password,
                row_factory=dict_row,
            ) as connection:
                existing = connection.execute(
                    """
                    SELECT id
                    FROM domain_catalog_candidates
                    WHERE COALESCE(raw_company_industry, '') = COALESCE(%s, '')
                      AND COALESCE(raw_position, '') = COALESCE(%s, '')
                      AND COALESCE(raw_duties, '') = COALESCE(%s, '')
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (raw_company_industry, raw_position, raw_duties),
                ).fetchone()
                payload = json.dumps(suggested_profile, ensure_ascii=False, default=str)
                if existing is not None:
                    connection.execute(
                        """
                        UPDATE domain_catalog_candidates
                        SET
                            suggested_domain_label = %s,
                            suggested_family = %s,
                            resolved_domain_code = %s,
                            suggested_profile_json = %s::jsonb,
                            last_seen_at = NOW(),
                            seen_count = seen_count + 1,
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (
                            suggested_profile.get("domain_label") or suggested_family,
                            suggested_family,
                            resolved_domain_code,
                            payload,
                            existing["id"],
                        ),
                    )
                    return int(existing["id"])
                row = connection.execute(
                    """
                    INSERT INTO domain_catalog_candidates (
                        raw_company_industry,
                        raw_position,
                        raw_duties,
                        suggested_domain_label,
                        suggested_family,
                        resolved_domain_code,
                        suggested_profile_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        raw_company_industry,
                        raw_position,
                        raw_duties,
                        suggested_profile.get("domain_label") or suggested_family,
                        suggested_family,
                        resolved_domain_code,
                        payload,
                    ),
                ).fetchone()
                return int(row["id"]) if row else None
        except Exception:
            return None

    def _post_chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.3,
        timeout_sec: int = 120,
        routing_key: str | None = None,
    ) -> str:
        return self.gateway.chat(
            messages,
            temperature=temperature,
            timeout_seconds=timeout_sec,
            routing_key=routing_key,
        )

    def normalize_duties(
        self,
        *,
        position: str | None,
        duties: str | None,
    ) -> list[str] | None:
        if not self.enabled or not duties:
            return None

        prompt = (
            "Нормализуй список должностных обязанностей сотрудника. "
            "Верни только JSON c полем normalized_duties, где будет массив строк. "
            "Нужно:\n"
            "1. убрать лишние формулировки, вводные слова и повторы;\n"
            "2. выделить самостоятельные смысловые единицы;\n"
            "3. разделить обязанности на отдельные действия и зоны ответственности;\n"
            "4. не добавлять новых обязанностей от себя;\n"
            "5. формулировать каждую обязанность коротко и предметно.\n\n"
            f"Должность: {position or 'Не указана'}\n"
            f"Исходный текст обязанностей: {duties}"
        )
        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Ты структурируешь должностные обязанности сотрудников в краткий и чистый список действий и зон ответственности.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
            )
            parsed = self._parse_json(raw)
            items = parsed.get("normalized_duties")
            if not isinstance(items, list):
                return None
            result = [str(item).strip(" -\n\t") for item in items if str(item).strip(" -\n\t")]
            return result or None
        except Exception:
            return None

    def determine_role(
        self,
        *,
        position: str | None,
        duties: str | None,
        normalized_duties: str | None,
        roles: list[dict[str, Any]],
    ) -> DeepSeekRoleDecision | None:
        if not self.enabled:
            return None

        roles_text = []
        for role in roles:
            roles_text.append(
                {
                    "code": role["code"],
                    "name": role["name"],
                    "short_definition": role.get("short_definition"),
                    "mission": role.get("mission"),
                    "typical_tasks": role.get("typical_tasks"),
                    "planning_horizon": role.get("planning_horizon"),
                    "impact_scale": role.get("impact_scale"),
                    "authority_allowed": role.get("authority_allowed"),
                    "role_limits": role.get("role_limits"),
                    "escalation_rules": role.get("escalation_rules"),
                    "role_vocabulary": role.get("personalization_variables"),
                }
            )

        prompt = (
            "Определи, к какой роли относится пользователь. "
            "Верни только JSON с полями role_code, confidence и rationale. "
            "role_code должен быть одним из предложенных кодов.\n\n"
            "Логика выбора:\n"
            "- если преобладает выполнение конкретных задач по правилам, инструкциям, SLA, с уточнением и эскалацией, это linear_employee;\n"
            "- если преобладает организация работы, координация, приоритеты, сроки, распределение задач и управление зависимостями, это manager;\n"
            "- если преобладает стратегия, изменения, системные решения, крупные риски и несколько групп стейкхолдеров, это leader.\n\n"
            f"Исходная должность: {position or 'Не указана'}\n"
            f"Исходные обязанности: {duties or 'Не указаны'}\n"
            f"Нормализованные обязанности: {normalized_duties or 'Не указаны'}\n"
            f"Доступные роли: {json.dumps(roles_text, ensure_ascii=False, default=str)}"
        )

        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Ты классифицируешь сотрудников по корпоративным ролям на основе масштаба ответственности, горизонта решений, полномочий, ограничений и характера задач.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
            )
            parsed = self._parse_json(raw)
            role_code = parsed.get("role_code")
            confidence = parsed.get("confidence")
            rationale = parsed.get("rationale")
            if isinstance(role_code, str):
                try:
                    confidence_value = float(confidence)
                except (TypeError, ValueError):
                    confidence_value = 0.8
                confidence_value = max(0.0, min(1.0, confidence_value))
                return DeepSeekRoleDecision(
                    role_code=role_code.strip(),
                    confidence=confidence_value,
                    rationale=str(rationale or "").strip(),
                )
        except Exception:
            return None
        return None

    def validate_profile_context_lists(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
        role_name: str | None,
        selected_role_name: str | None,
        selected_role_code: str | None,
        instruction_text: str | None,
        user_domain: str | None,
        domain_profile: dict[str, Any] | None,
        user_processes: list[str] | None,
        user_tasks: list[str] | None,
        user_stakeholders: list[str] | None,
        user_constraints: list[str] | None = None,
        user_artifacts: list[str] | None = None,
        user_systems: list[str] | None = None,
        user_success_metrics: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None

        payload = {
            "position": str(position or "").strip(),
            "duties": str(duties or "").strip(),
            "company_industry": str(company_industry or "").strip(),
            "role_name": str(role_name or "").strip(),
            "selected_role_name": str(selected_role_name or "").strip(),
            "selected_role_code": str(selected_role_code or "").strip(),
            "user_domain": str(user_domain or "").strip(),
            "domain_profile": dict(domain_profile or {}),
            "user_processes": [str(item).strip() for item in (user_processes or []) if str(item).strip()],
            "user_tasks": [str(item).strip() for item in (user_tasks or []) if str(item).strip()],
            "user_stakeholders": [str(item).strip() for item in (user_stakeholders or []) if str(item).strip()],
            "user_constraints": [str(item).strip() for item in (user_constraints or []) if str(item).strip()],
            "user_artifacts": [str(item).strip() for item in (user_artifacts or []) if str(item).strip()],
            "user_systems": [str(item).strip() for item in (user_systems or []) if str(item).strip()],
            "user_success_metrics": [str(item).strip() for item in (user_success_metrics or []) if str(item).strip()],
        }
        prompt = (
            f"{str(instruction_text or '').strip()}\n\n"
            "Ниже уже собранные списки персонализированного профиля. "
            "Твоя задача не строить профиль заново, а только проверить и очистить три списка: user_processes, user_tasks, user_stakeholders. "
            "Главный источник масштаба роли и допустимого управленческого контура — выбранная пользователем роль. "
            "Если выбранная роль указана, опирайся на нее как на основной источник интерпретации. "
            "Удали элементы, которые относятся к чужому домену, чужой функции, чужому подразделению или не имеют надежной опоры во входных данных пользователя. "
            "Ничего не добавляй от себя без явного основания. Сохраняй только реалистичные элементы, подтвержденные должностью, обязанностями, выбранной ролью и функциональным доменом пользователя. "
            "Верни только JSON с полями user_processes, user_tasks, user_stakeholders, warnings.\n\n"
            f"Данные профиля:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
        )
        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Проверь списки персонализированного профиля и верни только JSON без пояснений.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.12,
            )
            parsed = self._parse_json(raw)
            if not isinstance(parsed, dict):
                return None
            def _clean_list(value: Any) -> list[str]:
                if not isinstance(value, list):
                    return []
                return [self._sanitize_personalization_value(str(item)) for item in value if self._sanitize_personalization_value(str(item))]
            return {
                "user_processes": _clean_list(parsed.get("user_processes")),
                "user_tasks": _clean_list(parsed.get("user_tasks")),
                "user_stakeholders": _clean_list(parsed.get("user_stakeholders")),
                "warnings": _clean_list(parsed.get("warnings")),
            }
        except Exception:
            return None

    def generate_profile_context_lists(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
        role_name: str | None,
        selected_role_name: str | None,
        selected_role_code: str | None,
        instruction_text: str | None,
        user_domain: str | None,
        domain_profile: dict[str, Any] | None,
        user_constraints: list[str] | None = None,
        user_artifacts: list[str] | None = None,
        user_systems: list[str] | None = None,
        user_success_metrics: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None

        payload = {
            "position": str(position or "").strip(),
            "duties": str(duties or "").strip(),
            "company_industry": str(company_industry or "").strip(),
            "role_name": str(role_name or "").strip(),
            "selected_role_name": str(selected_role_name or "").strip(),
            "selected_role_code": str(selected_role_code or "").strip(),
            "user_domain": str(user_domain or "").strip(),
            "domain_profile": dict(domain_profile or {}),
            "user_constraints": [str(item).strip() for item in (user_constraints or []) if str(item).strip()],
            "user_artifacts": [str(item).strip() for item in (user_artifacts or []) if str(item).strip()],
            "user_systems": [str(item).strip() for item in (user_systems or []) if str(item).strip()],
            "user_success_metrics": [str(item).strip() for item in (user_success_metrics or []) if str(item).strip()],
        }
        prompt = (
            f"{str(instruction_text or '').strip()}\n\n"
            "Ниже входные данные для построения персонализированного профиля пользователя. "
            "Сформируй только три списка: user_processes, user_tasks, user_stakeholders. "
            "Выбранная пользователем роль — главный источник масштаба и уровня ответственности. "
            "Опирайся на должность, обязанности, выбранную роль, домен и подтвержденный функциональный контекст. "
            "Учитывай системы, рабочие артефакты, ограничения и метрики как сигналы реального контура работы пользователя. "
            "Если входных данных мало, аккуратно дострой недостающие процессы, задачи и стейкхолдеров на основе выбранной роли, должности, домена, систем, артефактов и ограничений. "
            "Такая достройка допустима только внутри реалистичного рабочего контура пользователя и не должна уводить в чужую функцию или чужой уровень ответственности. "
            "Не добавляй чужие процессы, чужие задачи и чужих стейкхолдеров без явного основания. "
            "Для user_tasks не копируй одну длинную сырую фразу из обязанностей целиком. "
            "Разложи обязанности на 4-8 отдельных, коротких и нормальных рабочих задач в форме действий. "
            "Каждая задача должна быть самостоятельной, конкретной и без повторения всей исходной формулировки целиком. "
            "Процессы и задачи должны звучать как реальные рабочие действия и участки работы, а не как абстрактные корпоративные формулы. "
            "Верни только JSON с полями user_processes, user_tasks, user_stakeholders.\n\n"
            f"Входные данные:\n{json.dumps(payload, ensure_ascii=False, indent=2, default=str)}"
        )
        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Сформируй списки персонализированного профиля и верни только JSON без пояснений.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.12,
            )
            parsed = self._parse_json(raw)
            if not isinstance(parsed, dict):
                return None

            def _clean_list(value: Any) -> list[str]:
                if not isinstance(value, list):
                    return []
                return [self._sanitize_personalization_value(str(item)) for item in value if self._sanitize_personalization_value(str(item))]

            return {
                "user_processes": _clean_list(parsed.get("user_processes")),
                "user_tasks": _clean_list(parsed.get("user_tasks")),
                "user_stakeholders": _clean_list(parsed.get("user_stakeholders")),
            }
        except Exception:
            return None

    def _parse_json(self, raw: str) -> dict[str, Any]:
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.replace("json", "", 1).strip()
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                return json.loads(text[start : end + 1])
            raise

    def _fallback_domain_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
        role_name: str | None,
    ) -> dict[str, Any]:
        family = self._detect_domain_family(
            position=position,
            duties=duties,
            company_industry=company_industry,
        )
        normalized_company_industry = self.normalize_company_industry(
            company_industry=company_industry,
            position=position,
            duties=duties,
        )
        domain = (
            self._preferred_domain_label_for_family(family)
            or normalized_company_industry
            or self._infer_domain(position=position, duties=duties, company_industry=company_industry)
        )
        process = self._infer_process(position=position, duties=duties)
        scenario = self._build_case_scenario_seed(
            domain=domain,
            process=process,
            position=position,
            duties=duties,
            role_name=role_name,
        )
        return {
            "domain_label": domain,
            "processes": [
                scenario["workflow_label"],
                scenario["critical_step"],
                scenario["request_type"],
            ],
            "tasks": self._normalize_string_list(
                scenario["ticket_titles"],
                fallback=["уточнение статуса", "фиксация следующего шага", "согласование результата"],
            ),
            "stakeholders": self._normalize_string_list(
                [scenario["primary_stakeholder"], scenario["adjacent_team"]],
                fallback=["смежная команда", "руководитель участка"],
            ),
            "systems": self._normalize_string_list(
                [scenario["system_name"], scenario["channel"], scenario["source_of_truth"]],
                fallback=[scenario["system_name"], scenario["source_of_truth"]],
            ),
            "artifacts": self._normalize_string_list(
                [scenario["source_of_truth"], scenario["work_items"]],
                fallback=[scenario["source_of_truth"]],
            ),
            "risks": self._normalize_string_list(
                [scenario["incident_impact"], scenario["business_impact"]],
                fallback=[scenario["incident_impact"], scenario["business_impact"]],
            ),
            "constraints": self._normalize_string_list(
                [scenario["limits_short"]],
                fallback=[scenario["limits_short"]],
            ),
        }

    def _normalize_domain_profile(self, raw: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
        result = dict(fallback)
        domain_label = self._sanitize_personalization_value(str(raw.get("domain_label") or ""))
        if domain_label:
            result["domain_label"] = domain_label
        for key in ("processes", "tasks", "stakeholders", "systems", "artifacts", "risks", "constraints"):
            result[key] = self._normalize_string_list(raw.get(key), fallback=result.get(key) or [])
        return result

    def _normalize_domain_profile_with_profile(
        self,
        raw: dict[str, Any],
        fallback: dict[str, Any],
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> dict[str, Any]:
        normalized = self._normalize_domain_profile(raw, fallback)
        family = self._detect_domain_family(position=position, duties=duties, company_industry=company_industry)
        preferred_label = self._preferred_domain_label_for_family(family)
        normalized_industry = self._fallback_normalize_company_industry(company_industry)
        current_label = str(normalized.get("domain_label") or "").strip()
        if preferred_label and (not current_label or current_label == normalized_industry or current_label == family):
            normalized["domain_label"] = preferred_label
        markers_map = self._domain_family_markers()
        primary_fields = ("processes", "tasks", "stakeholders", "systems", "artifacts")

        def _contains_markers(values: list[str] | str | None, markers: tuple[str, ...]) -> bool:
            if isinstance(values, str):
                return any(marker in values.lower() for marker in markers)
            return any(any(marker in str(item).lower() for marker in markers) for item in (values or []))

        fields = ("domain_label", "processes", "tasks", "stakeholders", "systems", "artifacts", "risks", "constraints")
        conflicting = [
            other_family
            for other_family, markers in markers_map.items()
            if other_family != family and any(_contains_markers(normalized.get(key), markers) for key in fields)
        ]
        if family == "generic":
            if conflicting:
                return fallback
            return normalized
        expected_markers = markers_map.get(family, ())
        has_expected = any(_contains_markers(normalized.get(key), expected_markers) for key in fields)
        conflicting_primary = [
            other_family
            for other_family, markers in markers_map.items()
            if other_family != family and any(_contains_markers(normalized.get(key), markers) for key in primary_fields)
        ]
        if conflicting_primary:
            return fallback
        if conflicting and not has_expected:
            return fallback
        return normalized

    def _preferred_domain_label_for_family(self, family: str | None) -> str | None:
        labels = {
            "engineering": "инженерно-конструкторской деятельности",
            "beauty": "салонных и бьюти-услуг",
            "maritime": "судоходства и морских перевозок",
            "horeca": "общественного питания и ресторанного сервиса",
            "food_production": "пищевого производства",
            "client_service": "клиентского сервиса",
            "it_support": "ИТ-поддержки",
            "business_analysis": "бизнес-аналитики",
            "finance": "финансового учета",
            "learning_and_development": "обучения и развития персонала",
            "hr": "управления персоналом",
            "logistics": "логистики",
        }
        return labels.get(str(family or "").strip().lower())

    def _build_case_scenario_seed(
        self,
        *,
        domain: str,
        process: str,
        position: str | None,
        duties: str | None,
        role_name: str | None,
    ) -> dict[str, str]:
        source = f"{domain} {process} {position or ''} {duties or ''} {role_name or ''}".lower()

        if any(word in source for word in ("ядер", "энергет", "инженер", "конструкт", "чертеж", "документац", "предприят", "энергоблок", "реактор", "кд")):
            return {
                "team_contour": "группа инженерно-конструкторской подготовки",
                "system_name": "PLM-система и реестр конструкторской документации",
                "channel": "карточка задания в PLM и замечания в листе согласования",
                "issue_summary": "комплект документации передан дальше, хотя замечания по чертежам и исходные данные закрыты не полностью",
                "critical_step": "проверка замечаний по чертежам, фиксация следующего шага и подтверждение готовности комплекта",
                "source_of_truth": "карточка задания, лист согласования и комплект конструкторской документации",
                "work_items": "комплект КД по узлу, замечания по чертежам и задание на доработку проектных решений",
                "error_examples": "неучтенное замечание по чертежу, неполный комплект исходных данных, передача документации без подтвержденной проверки",
                "workflow_name": "подготовка и проверка конструкторской документации",
                "workflow_label": "подготовка и проверка конструкторской документации",
                "participant_names": "Сергей, Ирина, Павел",
                "ticket_titles": "«Комплект чертежей по узлу передан без закрытия замечаний», «Не подтверждена проверка изменений в чертеже», «Доработка КД ушла в смежное подразделение без финального согласования»",
                "request_type": "согласование замечаний и подтверждение готовности комплекта документации",
                "data_sources": "карточки заданий, листы согласования и комплект КД",
                "primary_stakeholder": "смежное подразделение, главный конструктор и руководитель группы",
                "adjacent_team": "смежный проектный отдел",
                "behavior_issue": "документация передается дальше до полного закрытия замечаний и согласования исходных данных",
                "team_context": "группа инженерно-конструкторской подготовки",
                "business_impact": "сроки выпуска документации, качество проектных решений и риск повторных доработок",
                "deadline": "к контрольной дате выпуска комплекта",
                "limits_short": "нельзя передавать комплект дальше без проверки замечаний, подтверждения исходных данных и фиксации решений",
                "incident_type": "передача документации с незакрытыми замечаниями",
                "incident_impact": "возврат комплекта на доработку, срыв срока и дополнительная проверка",
                "involved_teams": "конструкторская группа и смежный проектный отдел",
            }
        if any(
            word in source
            for word in (
                "судоход",
                "моряк",
                "судно",
                "корабл",
                "капитан",
                "вахт",
                "навигац",
                "порт",
                "экипаж",
                "рейс",
                "мостик",
                "лоцман",
                "швартов",
            )
        ):
            return {
                "team_contour": "вахта судна и командный состав рейса",
                "system_name": "судовой журнал, навигационная сводка и журнал вахты",
                "channel": "запись в судовом журнале, сообщения с мостика и сменный журнал вахты",
                "issue_summary": "этап рейсовой или вахтенной работы отмечен как завершенный, хотя следующий шаг, подтверждение обстановки или согласование действий экипажа закрыты не полностью",
                "critical_step": "проверка навигационной обстановки, фиксация следующего шага в журнале и подтверждение действий вахты",
                "source_of_truth": "судовой журнал, навигационная сводка, журнал вахты и распоряжения капитана",
                "work_items": "записи о маневре, задачи вахты, подготовка к швартовке и согласование действий экипажа",
                "error_examples": "следующий шаг по маневру не зафиксирован, вахта передана без полного подтверждения обстановки, распоряжение капитана исполнено частично",
                "workflow_name": "ведения вахты и координации судовых операций",
                "workflow_label": "ведение вахты и координация судовых операций",
                "participant_names": "Капитан, старший помощник, вахтенный офицер",
                "ticket_titles": "«Вахта передана без фиксации следующего маневра», «Подготовка к швартовке не подтверждена в журнале», «Распоряжение капитана выполнено частично без отметки о результате»",
                "request_type": "подтверждение статуса судовой операции и следующего шага экипажа",
                "data_sources": "судовой журнал, навигационная сводка, журнал вахты и распоряжения капитана",
                "primary_stakeholder": "капитан, командный состав и смежная береговая служба",
                "adjacent_team": "береговая служба или следующая вахта",
                "behavior_issue": "вахтенные действия отмечаются как завершенные до полного подтверждения обстановки, фиксации следующего шага и передачи информации экипажу",
                "team_context": "вахта судна и командный состав рейса",
                "business_impact": "безопасность судовых операций, сроки рейса и согласованность действий экипажа",
                "deadline": "до начала следующего этапа рейса или передачи вахты",
                "limits_short": "нельзя подтверждать завершение судовой операции без записи в журнале, подтверждения обстановки и согласования следующего шага с командным составом",
                "incident_type": "неполная фиксация или передача судовой операции",
                "incident_impact": "ошибка в координации вахты, задержка следующего этапа рейса и дополнительная проверка обстановки",
                "involved_teams": "вахта судна, командный состав и береговая служба",
            }
        if any(word in source for word in ("космет", "парикмах", "салон", "уклад", "стриж", "волос", "beauty", "барберш")):
            return {
                "team_contour": "смена салона красоты",
                "system_name": "журнал записи клиентов и карта услуги",
                "channel": "запись клиента, комментарии администратора и карта услуги",
                "issue_summary": "услуга отмечена как завершенная, хотя итоговый результат или следующий шаг с клиентом не подтверждены",
                "critical_step": "подтверждение результата с клиентом, фиксация замечаний и согласование корректирующего действия",
                "source_of_truth": "карта клиента, журнал записи и комментарии администратора салона",
                "work_items": "записи клиентов, карты услуг, замечания по результату стрижки или укладки",
                "error_examples": "результат не подтвержден клиентом, замечание по услуге не зафиксировано, следующий шаг после жалобы не согласован",
                "workflow_name": "обслуживание клиентов в салоне красоты",
                "workflow_label": "обслуживание клиентов в салоне красоты",
                "participant_names": "Марина, Ольга, Светлана",
                "ticket_titles": "«Клиент не подтвердил результат стрижки», «Замечание по укладке не зафиксировано в карте услуги», «Повторный визит после спорного результата услуги»",
                "request_type": "уточнение результата услуги и следующего шага по клиенту",
                "data_sources": "карта клиента, журнал записи и комментарии администратора",
                "primary_stakeholder": "клиент салона, администратор и руководитель смены",
                "adjacent_team": "администратор салона",
                "behavior_issue": "результат услуги отмечается как завершенный до полного подтверждения со стороны клиента",
                "team_context": "смена салона красоты",
                "business_impact": "удовлетворенность клиента, повторные визиты и репутация салона",
                "deadline": "до конца текущей смены",
                "limits_short": "нельзя обещать клиенту изменения вне регламента услуги и нужно фиксировать все договоренности в карте клиента",
                "incident_type": "некорректное закрытие услуги или отсутствие фиксации следующего шага по клиенту",
                "incident_impact": "повторная жалоба клиента и дополнительная корректировка услуги",
                "involved_teams": "мастер смены и администратор салона",
            }
        if any(word in source for word in ("бармен", "бар", "ресторан", "общепит", "официант", "хостес", "коктейл", "гость", "меню")):
            return {
                "team_contour": "смена бара и зала",
                "system_name": "POS-система и журнал смены бара",
                "channel": "лента заказов, комментарии администратора и журнал смены",
                "issue_summary": "заказ гостя или сменное действие отмечены как завершенные, хотя результат для гостя или следующий шаг фактически не подтверждены",
                "critical_step": "подтверждение результата с гостем, фиксация замечаний и согласование следующего действия по смене",
                "source_of_truth": "POS-система, журнал смены и комментарии администратора зала",
                "work_items": "чеки гостей, заказы по бару, возвраты по позициям и замечания по обслуживанию",
                "error_examples": "заказ закрыт до подтверждения гостя, замечание по напитку не зафиксировано, следующий шаг по конфликтной ситуации не назначен",
                "workflow_name": "обслуживание гостей и работа бара",
                "workflow_label": "обслуживание гостей и работа бара",
                "participant_names": "Илья, Марина, Светлана",
                "ticket_titles": "«Гость не подтвердил результат по заказу» , «Замечание по коктейлю не зафиксировано в журнале смены», «Конфликт по чеку закрыт без согласованного следующего шага»",
                "request_type": "уточнение результата обслуживания и следующего шага по гостю",
                "data_sources": "POS-система, журнал смены и комментарии администратора",
                "primary_stakeholder": "гость, администратор зала и старший смены",
                "adjacent_team": "администратор зала",
                "behavior_issue": "заказы или спорные ситуации закрываются до фактического подтверждения результата со стороны гостя",
                "team_context": "смена бара и зала",
                "business_impact": "удовлетворенность гостей, возвраты по заказам и выручка смены",
                "deadline": "до закрытия текущей смены",
                "limits_short": "нельзя обещать гостю компенсацию или менять правила обслуживания без согласования со старшим смены и нужно фиксировать замечания в журнале",
                "incident_type": "некорректное закрытие заказа или конфликтной ситуации по гостю",
                "incident_impact": "жалоба гостя, повторное приготовление и задержка работы смены",
                "involved_teams": "бар, зал и администратор смены",
            }
        if any(word in source for word in ("пищев", "продукц", "партия", "упаков", "сырье", "маркиров", "карта партии", "линия производства", "отметка отк", "контролер отк")):
            return {
                "team_contour": "производственная смена пищевого участка",
                "system_name": "журнал смены, лист контроля партии и система учета производства",
                "channel": "журнал смены, отметки ОТК и карта партии",
                "issue_summary": "партия или этап производства отмечены как завершенные, хотя контроль качества или следующий шаг еще не подтверждены",
                "critical_step": "подтверждение параметров партии, фиксация отклонений и согласование следующего этапа производства",
                "source_of_truth": "карта партии, журнал смены, лист контроля качества и комментарии технолога",
                "work_items": "партии продукции, листы контроля, замечания ОТК и задания на упаковку",
                "error_examples": "партия передана дальше без отметки ОТК, отклонение по сырью не зафиксировано, следующий этап запущен без подтвержденного решения",
                "workflow_name": "выпуск и контроль партии пищевой продукции",
                "workflow_label": "выпуск и контроль партии пищевой продукции",
                "participant_names": "Технолог, мастер смены, контролер ОТК",
                "ticket_titles": "«Партия передана на упаковку без отметки ОТК», «Отклонение по сырью не закрыто в карте партии», «Маркировка запущена без подтверждения корректирующего действия»",
                "request_type": "подтверждение статуса партии и следующего этапа производства",
                "data_sources": "карта партии, журнал смены, лист контроля качества и комментарии технолога",
                "primary_stakeholder": "мастер смены, технолог и контролер ОТК",
                "adjacent_team": "участок упаковки или контроля качества",
                "behavior_issue": "следующий этап производства запускается до полного подтверждения параметров партии и фиксации отклонений",
                "team_context": "производственная смена пищевого участка",
                "business_impact": "сроки выпуска партии, качество продукции и риск возврата или списания",
                "deadline": "до передачи партии на следующий этап",
                "limits_short": "нельзя передавать партию дальше без отметки контроля качества и нужно фиксировать все отклонения в карте партии",
                "incident_type": "передача партии с неподтвержденным контролем качества",
                "incident_impact": "возврат партии, остановка следующего этапа и дополнительные проверки",
                "involved_teams": "производственный участок, ОТК и участок упаковки",
            }
        if any(word in source for word in ("информационн", "ит ", " техпод", "helpdesk", "service desk", "картридж", "принтер", "vpn", "программное обеспечение", "рабочее место", "учетн", "поддержка рабочих мест", "заявок пользователей")):
            return {
                "team_contour": "линия ИТ-поддержки рабочих мест",
                "system_name": "Service Desk и журнал обращений",
                "channel": "очередь заявок и комментарии в Service Desk",
                "issue_summary": "пользователь не получил подтвержденный результат по заявке и повторно обращается в поддержку",
                "critical_step": "проверка фактического результата, фиксация следующего шага и обновление пользователя",
                "source_of_truth": "карточка заявки, история комментариев и статус в Service Desk",
                "work_items": "заявки на установку ПО, инциденты с принтерами и запросы на восстановление доступа",
                "error_examples": "закрытие заявки без подтверждения результата, незафиксированный следующий шаг, возврат инцидента после повторного обращения",
                "workflow_name": "поддержка рабочих мест и обработка заявок пользователей",
                "workflow_label": "поддержка рабочих мест и заявок пользователей",
                "participant_names": "Анна, Ирина, Максим",
                "ticket_titles": "«Не устанавливается VPN-клиент», «После замены картриджа принтер печатает с полосами», «Нет доступа к корпоративной почте после переустановки ПО»",
                "request_type": "обновление статуса по заявке или инциденту",
                "data_sources": "карточки заявок, истории комментариев и статуса в Service Desk",
                "primary_stakeholder": "пользователь, руководитель смены поддержки и смежная линия",
                "adjacent_team": "вторая линия ИТ-поддержки",
                "behavior_issue": "сотрудник закрывает заявку по статусу раньше, чем пользователь подтверждает фактический результат",
                "team_context": "линия ИТ-поддержки рабочих мест",
                "business_impact": "сроки решения заявок, повторные обращения и доверие внутренних пользователей к поддержке",
                "deadline": "до конца рабочей смены",
                "limits_short": "нельзя закрывать заявку без подтверждения результата и нужно фиксировать все действия в системе",
                "incident_type": "некорректное закрытие заявки или инцидента",
                "incident_impact": "повторное обращение пользователя и задержка следующего шага по заявке",
                "involved_teams": "ваша смена поддержки и вторая линия ИТ-поддержки",
            }
        if any(word in source for word in ("логист", "склад", "достав", "маршрут")):
            return {
                "team_contour": "смена логистической координации",
                "system_name": "TMS и складской журнал операций",
                "channel": "рабочий чат смены и журнал отгрузок",
                "issue_summary": "заказ завис на этапе отгрузки, а статус в системе не совпадает с фактическим выполнением",
                "critical_step": "подтверждение статуса отгрузки и переназначение ответственного по смене",
                "source_of_truth": "карточка отгрузки, журнал маршрутов и комментарии смены",
                "work_items": "отгрузки с отклонением по сроку, возвраты, внутренние запросы на переупаковку",
                "error_examples": "необновленный статус доставки, пропущенная отметка о приемке, дублирование задач между сменами",
                "workflow_name": "исполнение логистических операций",
                "workflow_label": "координация отгрузок и доставки",
                "participant_names": "Алексей, Марина, Олег",
                "ticket_titles": "«Отгрузка не ушла в рейс», «Статус доставки не обновлен», «Возврат на склад без комментария»",
                "request_type": "подтверждение статуса отгрузки",
                "data_sources": "карточки отгрузки, журнал маршрутов и комментарии смены",
                "primary_stakeholder": "логист, склад и руководитель смены",
                "adjacent_team": "складская смена",
                "behavior_issue": "ключевые действия выполняются без синхронизации со смежной сменой",
                "team_context": "смена логистической координации",
                "business_impact": "сроки отгрузки и обещания клиентам по доставке",
                "deadline": "до конца смены",
                "limits_short": "нельзя менять внешние сроки без согласования и нужно фиксировать статус в системе",
                "incident_type": "расхождение статуса отгрузки с фактическим выполнением",
                "incident_impact": "задержки в доставке и повторные ручные проверки",
                "involved_teams": "логистическая смена и складская команда",
            }
        if any(word in source for word in ("аналит", "требован", "бизнес-постанов", "постановк", "тз", "jira", "story", "критерии приемки")):
            return {
                "team_contour": "команда аналитики и постановки задач",
                "system_name": "Jira и база требований",
                "channel": "комментарии к задаче в Jira",
                "issue_summary": "задача была отмечена как выполненная, хотя согласованное ТЗ и итоговая логика остались непроясненными",
                "critical_step": "уточнение, что именно согласовано, и фиксация следующего шага по задаче",
                "source_of_truth": "карточка задачи, история комментариев и база требований",
                "work_items": "истории пользователя, запросы на доработку, дефекты после релиза",
                "error_examples": "неполные критерии приемки, незафиксированная договоренность по ТЗ, конфликт приоритетов",
                "workflow_name": "сбор и согласование требований",
                "workflow_label": "подготовка требований и постановка задач",
                "participant_names": "Никита, Дарья, Константин",
                "ticket_titles": "«ТЗ не согласовано, но задача уже закрыта», «Story без критериев приемки», «Доработка ушла в разработку без финальной договоренности»",
                "request_type": "уточнение и согласование требований по задаче",
                "data_sources": "карточки Jira, базу требований и комментарии команды",
                "primary_stakeholder": "заказчик, аналитик и команда разработки",
                "adjacent_team": "команда разработки",
                "behavior_issue": "задачи уходят в работу без единого понимания объема и критериев готовности",
                "team_context": "команда аналитики и постановки задач",
                "business_impact": "сроки реализации доработки и качество результата после релиза",
                "deadline": "к концу рабочего дня",
                "limits_short": "нельзя отправлять задачу в работу без согласованного объема и критериев готовности",
                "incident_type": "запуск работы по неполным требованиям",
                "incident_impact": "переделки, конфликт приоритетов и сдвиг срока релиза",
                "involved_teams": "аналитики и команда разработки",
            }
        if any(word in source for word in ("финанс", "счет", "оплат", "бюджет", "платеж")):
            return {
                "team_contour": "группа финансового согласования",
                "system_name": "1С и реестр платежных согласований",
                "channel": "очередь согласований и комментарии в карточке заявки",
                "issue_summary": "согласование платежа остановилось из-за расхождения данных и отсутствия подтвержденного следующего шага",
                "critical_step": "уточнение ответственного за согласование и фиксация срока следующего действия",
                "source_of_truth": "карточка заявки, история согласования и комментарии в 1С",
                "work_items": "заявки на оплату, срочные согласования, возвраты документов на доработку",
                "error_examples": "расхождение в сумме заявки, отсутствие подтверждающего документа, пропущенный срок согласования",
                "workflow_name": "финансовое согласование заявок",
                "workflow_label": "согласование платежей и заявок",
                "participant_names": "Елена, Сергей, Павел",
                "ticket_titles": "«Платеж завис на согласовании», «Возврат заявки из-за расхождения суммы», «Срочный счет без подтверждающих документов»",
                "request_type": "согласование платежа",
                "data_sources": "карточки заявки, историю согласования и комментарии в 1С",
                "primary_stakeholder": "инициатор заявки, финансовый контролер и руководитель подразделения",
                "adjacent_team": "финансовый контроль",
                "behavior_issue": "следующий шаг по согласованию не фиксируется вовремя",
                "team_context": "команда финансового согласования",
                "business_impact": "сроки оплаты и выполнение обязательств перед контрагентом",
                "deadline": "в течение рабочего дня",
                "limits_short": "нельзя проводить платеж без полного комплекта подтверждений",
                "incident_type": "остановка согласования заявки",
                "incident_impact": "задержка платежа и повторный цикл согласования",
                "involved_teams": "финансовый контроль и инициирующее подразделение",
            }
        if self._is_client_service_profile(position=position, duties=duties, company_industry=None):
            return {
                "team_contour": "команда клиентской поддержки и сервисной координации",
                "system_name": "CRM и журнал клиентских обращений",
                "channel": "очередь обращений, карточка клиента и служебные комментарии в CRM",
                "issue_summary": "по обращению клиента не зафиксирован следующий шаг или клиент не получил согласованное обновление по статусу",
                "critical_step": "подтверждение статуса обращения, фиксация следующего шага и согласование срока обратной связи клиенту",
                "source_of_truth": "карточка обращения, история коммуникации в CRM и внутренние комментарии команды",
                "work_items": "жалобы клиентов, запросы на обратную связь, эскалации по сервису и обращения с просроченным ответом",
                "error_examples": "клиенту не отправлено обновление, срок ответа сорван, эскалация ушла без владельца, смежная команда не подтвердила следующий шаг",
                "workflow_name": "обработка клиентских обращений и сервисная координация",
                "workflow_label": "клиентская поддержка и сопровождение обращений",
                "participant_names": "Мария, Олег, Светлана",
                "ticket_titles": [
                    "Клиент не получил ответ по обращению в обещанный срок",
                    "Жалоба эскалирована без назначенного владельца",
                    "Статус обращения обновлен в CRM, но клиент не уведомлен",
                ],
                "request_type": "обновление клиента по обращению и фиксация следующего шага",
                "data_sources": "карточки обращений, история переписки в CRM, комментарии смежных команд и журнал эскалаций",
                "primary_stakeholder": "клиент, руководитель клиентской поддержки и смежная сервисная команда",
                "adjacent_team": "смежная команда исполнения или экспертная линия",
                "behavior_issue": "команда обновляет статус обращения внутри системы, но не синхронизирует следующий шаг с клиентом и смежниками",
                "team_context": "команда клиентской поддержки и сервисной координации",
                "business_impact": "удовлетворенность клиента, сроки ответа и риск повторных жалоб",
                "deadline": "клиент ждет обновление до конца рабочего дня по SLA",
                "limits_short": "нельзя обещать клиенту срок или решение без подтверждения от ответственной команды и нужно фиксировать все обновления в CRM",
                "incident_type": "потеря следующего шага или статуса по клиентскому обращению",
                "incident_impact": "повторная жалоба клиента, эскалация и снижение доверия к сервису",
                "involved_teams": "клиентская поддержка, смежная сервисная команда и руководитель направления",
            }
        if any(word in source for word in ("обучен", "l&d", "lms", "курс", "тренинг", "учебн", "развит", "подрядчик", "эксперт")):
            return {
                "team_contour": "команда обучения и развития персонала",
                "system_name": "LMS, HRM и план-график обучения",
                "channel": "почта, календарь обучения и карточка программы в LMS/HRM",
                "issue_summary": "потребность в обучении или следующий шаг по программе не зафиксированы вовремя, из-за чего подготовка или проведение обучения останавливаются",
                "critical_step": "уточнение потребности, согласование формата программы и фиксация владельца следующего шага",
                "source_of_truth": "бриф на обучение, программа курса, карточка обучения в LMS/HRM и комментарии заказчика",
                "work_items": "запросы на обучение, программы курсов, списки участников, задачи подрядчику и формы обратной связи",
                "error_examples": "потребность в обучении понята неполно, программа не согласована в срок, подрядчик не получил подтвержденное ТЗ, обратная связь не собрана после обучения",
                "workflow_name": "планирование и организация обучения сотрудников",
                "workflow_label": "обучение и развитие персонала",
                "participant_names": "Елена, Наталья, Сергей",
                "ticket_titles": [
                    "Руководитель не подтвердил финальную потребность в обучении",
                    "Программа курса не согласована к старту",
                    "Подрядчик ждет утвержденное ТЗ по обучению",
                ],
                "request_type": "согласование обучения и следующего шага по программе",
                "data_sources": "брифы на обучение, карточки программ в LMS/HRM, календарь обучения и обратная связь участников",
                "primary_stakeholder": "руководитель подразделения, участники обучения и L&D-менеджер",
                "adjacent_team": "внутренние эксперты, HR / L&D-команда и внешний подрядчик",
                "behavior_issue": "следующий шаг по обучению не фиксируется вовремя или программа запускается без полного согласования потребности и ограничений",
                "team_context": "команда обучения и развития персонала",
                "business_impact": "срыв сроков запуска обучения, низкая вовлеченность участников и снижение эффекта программы",
                "deadline": "до старта программы осталось 3 рабочих дня",
                "limits_short": "нельзя обещать сроки, формат или результат обучения без согласования с заказчиком, графиком подразделения и доступностью эксперта или подрядчика",
                "incident_type": "срыв или остановка подготовки программы обучения",
                "incident_impact": "перенос обучения, потеря доверия заказчика и повторный цикл согласования",
                "involved_teams": "L&D-команда, руководитель подразделения, внутренние эксперты и подрядчик",
            }
        if any(word in source for word in ("hr", "персонал", "подбор", "адаптац", "сотрудник")):
            return {
                "team_contour": "команда подбора и адаптации",
                "system_name": "HRM и реестр кандидатов",
                "channel": "рабочий чат рекрутинга и карточка кандидата",
                "issue_summary": "по кандидату или сотруднику не зафиксирован следующий шаг, из-за чего процесс адаптации или подбора остановился",
                "critical_step": "назначение владельца следующего шага и фиксация срока обратной связи",
                "source_of_truth": "карточка кандидата, история статусов и комментарии в HRM",
                "work_items": "интервью, офферы, задачи по адаптации, запросы на обратную связь",
                "error_examples": "пропущенная обратная связь кандидату, незафиксированное решение по этапу, дублирование задач по адаптации",
                "workflow_name": "подбор и адаптация сотрудников",
                "workflow_label": "подбор и выход сотрудников",
                "participant_names": "Ольга, Виктор, Ксения",
                "ticket_titles": "«Кандидату не дали обратную связь после интервью», «Оффер не согласован в срок», «Задачи по адаптации без ответственного»",
                "request_type": "обратная связь кандидату или сотруднику",
                "data_sources": "карточки кандидата, историю статусов и комментарии в HRM",
                "primary_stakeholder": "кандидат, руководитель и HR-партнер",
                "adjacent_team": "команда подбора",
                "behavior_issue": "следующий шаг по кандидату или сотруднику не фиксируется вовремя",
                "team_context": "команда подбора и адаптации",
                "business_impact": "сроки выхода сотрудника и качество опыта кандидата",
                "deadline": "в течение ближайших двух дней",
                "limits_short": "нельзя обещать решение без согласования с руководителем",
                "incident_type": "потеря следующего шага по кандидату или сотруднику",
                "incident_impact": "срыв сроков подбора или адаптации и потеря доверия",
                "involved_teams": "HR-команда и нанимающий руководитель",
            }

        return {
            "team_contour": "рабочая группа участка",
            "system_name": "рабочий журнал и внутренний реестр задач",
            "channel": "рабочий журнал, служебные комментарии и внутренняя переписка команды",
            "issue_summary": "часть работы движется дальше без ясной фиксации следующего шага, владельца и подтверждения результата",
            "critical_step": "фиксирование следующего шага, ответственного и подтверждение результата по этапу работы",
            "source_of_truth": "рабочий журнал, карточка этапа и комментарии по текущей задаче",
            "work_items": "рабочие задачи участка, этапы выполнения и внутренние запросы на уточнение",
            "error_examples": "неполные входные данные, дублирование действий, пропущенная фиксация следующего шага",
            "workflow_name": process,
            "workflow_label": self._humanize_process_name(process),
            "participant_names": "Анна, Дмитрий, Игорь",
            "ticket_titles": "«Срочный внутренний запрос без владельца», «Этап работы не подтвержден в журнале», «Задача передана дальше без следующего шага»",
            "request_type": "уточнение статуса этапа работы и следующего шага",
            "data_sources": "рабочий журнал, карточки этапов и внутренние комментарии команды",
            "primary_stakeholder": "инициатор задачи, смежная команда и руководитель участка",
            "adjacent_team": "смежная рабочая группа",
            "behavior_issue": "часть задач выполняется без ясного владельца, подтвержденного результата и зафиксированного следующего шага",
            "team_context": "рабочая группа участка",
            "business_impact": "сроки выполнения работы, предсказуемость процесса и нагрузка на команду",
            "deadline": "в течение рабочего дня",
            "limits_short": "нельзя менять внешние приоритеты или подтверждать завершение этапа без фиксации результата и согласования следующего шага",
            "incident_type": "разрыв в передаче этапа работы или неполная фиксация результата",
            "incident_impact": "срыв срока, повторная работа и путаница в ответственности",
            "involved_teams": "ваш участок и смежная рабочая группа",
        }

    def _detect_domain_family(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> str:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        # L&D specialists often describe their work as "разработка программ
        # обучения". Check that explicit domain before the broad engineering
        # marker "разработ", otherwise training profiles become software or
        # engineering profiles.
        if self._is_learning_and_development_profile(
            position=position,
            duties=duties,
            company_industry=company_industry,
        ):
            return "learning_and_development"
        if self._is_engineering_industry_profile(position=position, duties=duties, company_industry=company_industry):
            return "engineering"
        if self._is_beauty_industry_profile(position=position, duties=duties, company_industry=company_industry):
            return "beauty"
        if any(
            word in source
            for word in (
                "судоход",
                "моряк",
                "судно",
                "корабл",
                "капитан",
                "вахт",
                "навигац",
                "порт",
                "экипаж",
                "рейс",
                "мостик",
                "лоцман",
                "швартов",
            )
        ):
            return "maritime"
        if any(word in source for word in ("бармен", "бар", "ресторан", "общепит", "официант", "хостес", "коктейл", "гость", "меню")):
            return "horeca"
        if any(word in source for word in ("пищев", "продукц", "партия", "упаков", "сырье", "маркиров", "карта партии", "линия производства", "отметка отк", "контролер отк")):
            return "food_production"
        if self._is_client_service_profile(position=position, duties=duties, company_industry=company_industry):
            return "client_service"
        if self._is_it_support_profile(position=position, duties=duties, company_industry=company_industry):
            return "it_support"
        if any(word in source for word in ("аналит", "требован", "бизнес-постанов", "постановк", "тз", "jira", "story", "критерии приемки")):
            return "business_analysis"
        if any(word in source for word in ("финанс", "оплат", "счет", "бюджет", "платеж", "банк")):
            return "finance"
        if any(word in source for word in ("hr", "персонал", "подбор", "адаптац", "кадр", "рекрут")):
            return "hr"
        if any(word in source for word in ("логист", "склад", "достав", "маршрут", "отгруз")):
            return "logistics"
        return "generic"

    def _domain_family_markers(self) -> dict[str, tuple[str, ...]]:
        return {
            "engineering": ("plm", "чертеж", "кд", "конструкт", "документац", "реактор", "энергоблок", "лист согласования"),
            "beauty": ("салон", "стриж", "уклад", "волос", "карта услуги", "администратор салона", "клиент салона"),
            "maritime": ("судно", "корабл", "капитан", "вахт", "рейс", "порт", "экипаж", "судовой журнал", "мостик", "навигац"),
            "horeca": ("бар", "бармен", "гость", "коктейл", "барная стойка", "ресторан", "заказ гостя", "касса"),
            "food_production": ("партия", "упаков", "сырье", "маркиров", "сменный журнал", "контроль качества", "карта партии", "линия производства", "отметка отк", "контролер отк"),
            "client_service": ("клиентск", "внешний клиент", "обращение клиента", "жалоб", "crm", "сервис", "эскалац"),
            "it_support": ("service desk", "jira", "vpn", "картридж", "принтер", "инцидент", "эскалац", "заявк", "учетн", "вторая линия"),
            "business_analysis": ("тз", "требован", "story", "критерии приемки", "jira", "аналитик"),
            "finance": ("платеж", "1с", "счет", "бюджет", "согласование оплаты"),
            "hr": ("кандидат", "оффер", "hrm", "адаптац", "рекрут", "кадров", "подбор персонала"),
            "learning_and_development": ("обучен", "l&d", "lms", "курс", "тренинг", "учебн", "подрядчик", "эксперт", "программа обучения", "эффективность обучения"),
            "logistics": ("отгруз", "маршрут", "склад", "достав", "tms"),
        }

    def _fallback_normalize_company_industry(self, company_industry: str | None) -> str | None:
        original = (company_industry or "").strip()
        if not original:
            return None
        original = re.sub(r"\s+роль\s*:\s*.+$", "", original, flags=re.IGNORECASE).strip(" /")
        cleaned = original.lower().replace("ё", "е")
        if not cleaned:
            return None
        mapping = [
            (("банк", "финанс", "страх", "инвест"), "финансовых услуг"),
            (("it", "ит", "айти", "software", "saas", "цифров", "разработк", "продукт", "jira", "тз"), "информационных технологий"),
            (("ритейл", "рознич", "магазин", "e-commerce", "ecommerce", "маркетплейс"), "розничной торговли"),
            (("логист", "склад", "достав", "транспорт"), "логистики и транспорта"),
            (("телеком", "связ", "оператор"), "телекоммуникаций"),
            (("медиц", "здрав", "фарма", "клиник"), "здравоохранения и фармацевтики"),
            (("образован", "обучен", "университет", "школ"), "образования"),
            (("производ", "завод", "фабрик", "промышл"), "производства"),
            (("строит", "девелоп", "недвиж"), "строительства и недвижимости"),
            (("госс", "государ", "муницип", "бюджет"), "государственного сектора"),
            (("энерг", "нефт", "газ", "электр"), "энергетики"),
            (("судоход", "морск", "судно", "корабл", "порт", "экипаж", "рейс"), "судоходства и морских перевозок"),
            (("агро", "сельск", "ферм"), "агропромышленного комплекса"),
            (("маркет", "реклам", "бренд", "pr"), "маркетинга и рекламы"),
        ]
        for hints, value in mapping:
            if any(hint in cleaned for hint in hints):
                return value
        return original or None

    def _humanize_process_name(self, process: str | None) -> str:
        value = (process or "").strip()
        lowered = value.lower()
        mapping = {
            "обработки клиентских обращений": "работа с клиентскими обращениями",
            "исполнения логистических операций": "координация отгрузок и доставки",
            "финансового согласования": "согласование платежей",
            "финансовое согласование заявок": "согласование платежей и заявок",
            "сбора и согласования требований": "подготовка требований и постановка задач",
            "подбора и адаптации сотрудников": "подбор и выход сотрудников",
            "исполнения ключевого рабочего процесса": "текущая операционная работа команды",
        }
        return mapping.get(lowered, value or "текущая операционная работа команды")

    def _infer_domain(self, *, position: str | None, duties: str | None, company_industry: str | None = None) -> str:
        source = f"{position or ''} {duties or ''}".lower()
        if any(hint in source for hint in ("обучен", "l&d", "lms", "курс", "тренинг", "учебн", "развит")):
            return "обучения и развития персонала"
        if self._is_engineering_industry_profile(position=position, duties=duties, company_industry=company_industry):
            return "разработки программных продуктов"
        if self._is_it_support_profile(position=position, duties=duties, company_industry=company_industry):
            return "ИТ-поддержки"
        if any(hint in source for hint in ("аналит", "требован", "бизнес-постанов", "постановк", "jira", "story", "критерии приемки")):
            return "бизнес-аналитики"
        company_value = self._fallback_normalize_company_industry(company_industry)
        if company_value:
            return company_value
        if self._is_client_service_profile(position=position, duties=duties, company_industry=company_industry):
            return "клиентского сервиса"
        mapping = [
            (("ядер", "энергет", "инженер", "конструкт", "чертеж", "документац", "реактор", "энергоблок"), "инженерно-конструкторской деятельности"),
            (("космет", "парикмах", "салон", "уклад", "стриж", "волос", "beauty"), "салонных и бьюти-услуг"),
            (("судоход", "моряк", "судно", "корабл", "капитан", "вахт", "навигац", "порт", "экипаж", "рейс", "мостик"), "судоходства и морских перевозок"),
            (("бармен", "бар", "ресторан", "общепит", "официант", "хостес", "коктейл", "гость", "меню"), "общественного питания и ресторанного сервиса"),
            (("пищев", "продукц", "партия", "упаков", "сырье", "маркиров", "карта партии", "линия производства", "отметка отк", "контролер отк"), "пищевого производства"),
            (("аналитик", "бизнес", "постановк", "требован"), "бизнес-аналитики"),
            (("картридж", "принтер", "программное обеспечение", "рабочее место", "учетн", "техпод", "helpdesk"), "ИТ-поддержки"),
            (("обучен", "l&d", "lms", "курс", "тренинг", "учебн", "развит"), "обучения и развития персонала"),
            (("hr", "персонал", "подбор", "сотрудник", "кадров"), "управления персоналом"),
            (("поддержк", "обращен", "клиент", "сервис"), "клиентского сервиса"),
            (("финанс", "бюджет", "оплат", "счет"), "финансового учета"),
            (("логист", "постав", "склад", "достав"), "логистики"),
            (("продаж", "crm", "сделк"), "продаж"),
            (("маркет", "кампан", "трафик"), "маркетинга"),
            (("проект", "delivery", "roadmap"), "проектного управления"),
        ]
        for hints, value in mapping:
            if any(hint in source for hint in hints):
                return value
        return "операционной деятельности"

    def _infer_process(self, *, position: str | None, duties: str | None) -> str:
        source = f"{position or ''} {duties or ''}".lower()
        if any(word in source for word in ("ядер", "энергет", "инженер", "конструкт", "чертеж", "документац", "реактор", "энергоблок")):
            return "подготовки и проверки конструкторской документации"
        if any(
            word in source
            for word in (
                "разработ",
                "developer",
                "backend",
                "frontend",
                "fullstack",
                "full stack",
                "devops",
                "python",
                "java",
                "golang",
                "javascript",
                "typescript",
                "ml",
                "machine learning",
                "data science",
                "прод",
                "релиз",
                "деплой",
                "код",
            )
        ):
            return "разработки, вывода в прод и сопровождения программных решений"
        if any(word in source for word in ("космет", "парикмах", "салон", "уклад", "стриж", "волос", "beauty")):
            return "обслуживания клиентов в салоне красоты"
        if any(word in source for word in ("судоход", "моряк", "судно", "корабл", "капитан", "вахт", "навигац", "порт", "экипаж", "рейс", "мостик")):
            return "ведения вахты и координации судовых операций"
        if any(word in source for word in ("бармен", "бар", "ресторан", "общепит", "официант", "хостес", "коктейл", "гость", "меню")):
            return "обслуживания гостей и работы бара"
        if any(word in source for word in ("пищев", "продукц", "партия", "упаков", "сырье", "маркиров", "карта партии", "линия производства", "отметка отк", "контролер отк")):
            return "выпуска и контроля партии пищевой продукции"
        if any(word in source for word in ("постановк", "требован", "аналитик", "бизнес")):
            return "сбора и согласования требований"
        if self._is_client_service_profile(position=position, duties=duties, company_industry=None):
            return "обработки клиентских обращений и координации сервиса"
        if any(word in source for word in ("картридж", "принтер", "программное обеспечение", "рабочее место", "учетн", "техпод", "helpdesk")):
            return "поддержки рабочих мест и обработки заявок пользователей"
        if any(word in source for word in ("обучен", "l&d", "lms", "курс", "тренинг", "учебн", "развит")):
            return "планирования и организации обучения сотрудников"
        if any(word in source for word in ("персонал", "hr", "подбор")):
            return "подбора и адаптации сотрудников"
        if any(word in source for word in ("поддержк", "обращен", "клиент")):
            return "обработки клиентских обращений"
        if any(word in source for word in ("финанс", "бюджет")):
            return "финансового согласования"
        if any(word in source for word in ("логист", "склад", "достав")):
            return "исполнения логистических операций"
        return "исполнения ключевого рабочего процесса"

    def _is_beauty_industry_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        return any(
            word in source
            for word in (
                "космет",
                "парикмах",
                "салон",
                "уклад",
                "стриж",
                "волос",
                "beauty",
                "клиент салона",
                "барберш",
            )
        )

    def _is_client_service_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        explicit_phrases = (
            "клиентская поддержка",
            "клиентский сервис",
            "customer support",
            "успешность клиентов",
            "customer success",
        )
        if any(phrase in source for phrase in explicit_phrases):
            return True
        has_client_anchor = any(word in source for word in ("клиент", "клиентск", "заказчик", "crm"))
        has_service_context = any(
            word in source
            for word in ("обращен", "жалоб", "эскалац", "sla", "сервис", "поддержк", "ответ")
        )
        return has_client_anchor and has_service_context

    def _is_engineering_industry_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        return any(
            word in source
            for word in (
                "ядер",
                "энергет",
                "инженер",
                "разработ",
                "developer",
                "software",
                "backend",
                "frontend",
                "fullstack",
                "full stack",
                "devops",
                "ml",
                "machine learning",
                "data science",
                "python",
                "java",
                "golang",
                "go developer",
                "c++",
                "c#",
                "javascript",
                "typescript",
                "sql",
                "api",
                "микросервис",
                "платформ",
                "прод",
                "production",
                "релиз",
                "деплой",
                "repo",
                "git",
                "код",
                "конструкт",
                "чертеж",
                "документац",
                "предприят",
                "энергоблок",
                "реактор",
                "кд",
            )
        )

    def _is_it_support_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        return any(
            word in source
            for word in (
                "техпод",
                "helpdesk",
                "service desk",
                "системный администратор",
                "картридж",
                "принтер",
                "vpn",
                "рабочее место",
                "учетн",
                "программное обеспечение",
            )
        )

    def _is_learning_and_development_profile(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        return any(
            marker in source
            for marker in (
                "корпоративн обучен",
                "обучен",
                "l&d",
                "learning and development",
                "lms",
                "курс",
                "тренинг",
                "учебн",
                "программ развития",
                "развитие персонала",
            )
        )

    def _normalize_string_list(self, raw: Any, *, fallback: list[str]) -> list[str]:
        if isinstance(raw, list):
            items = [self._sanitize_personalization_value(str(item)) for item in raw]
        elif isinstance(raw, str):
            items = [
                self._sanitize_personalization_value(part.strip(" -—\n\t«»\""))
                for part in re.split(r"[,;]\s*|\n+", raw)
                if part.strip(" -—\n\t«»\"")
            ]
        else:
            items = []
        cleaned = [item for item in items if item]
        return cleaned or [item for item in fallback if item]

    def _sanitize_personalization_value(self, value: str) -> str:
        cleaned = (value or "").strip().strip(".")
        lowered = cleaned.lower()
        if lowered in {"изменений нет", "нет изменений", "нет измеенний", "не изменилось", "не изменений", "без изменений"}:
            return ""
        if cleaned.startswith("{") and cleaned.endswith("}"):
            cleaned = cleaned[1:-1].strip()
        return cleaned

    def _should_use_llm_company_industry(
        self,
        *,
        company_industry: str,
        position: str | None,
        duties: str | None,
    ) -> bool:
        cleaned = str(company_industry or "").strip()
        if not cleaned:
            return False
        lowered = cleaned.lower()
        family = self._detect_domain_family(
            position=position,
            duties=duties,
            company_industry=company_industry,
        )
        if family != "generic":
            return False
        if len(lowered) <= 48 and not any(ch in lowered for ch in ",.;:!?/\\"):
            return False
        return True

    def normalize_company_industry(
        self,
        *,
        company_industry: str | None,
        position: str | None = None,
        duties: str | None = None,
    ) -> str | None:
        cleaned = (company_industry or "").strip()
        if not cleaned:
            return None

        fallback = self._fallback_normalize_company_industry(cleaned)
        cache_key = (
            cleaned.lower(),
            str(position or "").strip().lower(),
            str(duties or "").strip().lower(),
        )
        cached = self._company_industry_cache.get(cache_key)
        if cached:
            return cached
        if not self.enabled or not self._should_use_llm_company_industry(
            company_industry=cleaned,
            position=position,
            duties=duties,
        ):
            self._company_industry_cache[cache_key] = fallback
            return fallback

        prompt = (
            "Нормализуй сферу деятельности компании до краткой предметной формулировки в родительном падеже. "
            "Верни только JSON с полем company_industry_normalized. "
            "Примеры корректного формата: "
            "\"финансовых услуг\", \"информационных технологий\", \"розничной торговли\", \"логистики и транспорта\". "
            "Не добавляй пояснений и не придумывай новую отрасль, если исходный ввод уже понятен.\n\n"
            f"Сфера деятельности компании: {cleaned}\n"
            f"Должность пользователя: {position or 'Не указана'}\n"
            f"Обязанности пользователя: {duties or 'Не указаны'}"
        )
        try:
            raw = self._post_chat(
                [
                    {
                        "role": "system",
                        "content": "Ты нормализуешь отрасли и сферы деятельности компаний для внутренних профилей сотрудников.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.1,
            )
            parsed = self._parse_json(raw)
            normalized = str(parsed.get("company_industry_normalized") or "").strip()
            result = normalized or fallback
            self._company_industry_cache[cache_key] = result
            return result
        except Exception:
            self._company_industry_cache[cache_key] = fallback
            return fallback


    def _should_prioritize_runtime_domain(
        self,
        *,
        position: str | None,
        duties: str | None,
        company_industry: str | None,
    ) -> bool:
        source = f"{position or ''} {duties or ''} {company_industry or ''}".lower()
        if self._is_learning_and_development_profile(
            position=position,
            duties=duties,
            company_industry=company_industry,
        ):
            return True
        if self._is_engineering_industry_profile(position=position, duties=duties, company_industry=company_industry):
            return True
        if self._is_it_support_profile(position=position, duties=duties, company_industry=company_industry):
            return True
        return any(
            word in source
            for word in (
                "аналит",
                "требован",
                "business analyst",
                "бизнес-постанов",
                "jira",
                "story",
                "критерии приемки",
            )
        )

    def should_prioritize_runtime_domain(self, **kwargs: Any) -> bool:
        return self._should_prioritize_runtime_domain(**kwargs)

    def detect_domain_family(self, **kwargs: Any) -> str:
        return self._detect_domain_family(**kwargs)

    def _build_deepseek_routing_key(self, routing_key: str | None, messages: list[dict[str, str]]) -> str:
        return self.gateway.build_routing_key(routing_key, messages)

    def _get_deepseek_key_chain(self, routing_key: str | None, messages: list[dict[str, str]]) -> list[str]:
        return self.gateway.get_key_chain(routing_key, messages)

deepseek_client=DeepSeekClient()
