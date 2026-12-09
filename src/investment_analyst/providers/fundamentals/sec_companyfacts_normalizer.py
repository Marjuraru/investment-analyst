"""Select explicit SEC Company Facts and normalize them into observations."""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from uuid import UUID, uuid5

from investment_analyst.core.models import (
    DataFrequency,
    DataQuality,
    NormalizedObservation,
    RawRecord,
    SourceReference,
)
from investment_analyst.providers.asset_config import (
    SecAccountingStandard,
    SecAssetConfiguration,
)
from investment_analyst.providers.fundamentals.sec_fact_models import (
    ASSET_ID,
    COMPANYFACTS_SCHEMA_VERSION,
    DEI_SHARES_FIELD_NAME,
    DEI_SHARES_TRANSFORMATION_VERSION,
    DEI_TAXONOMY,
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    REVENUE_FIELD_NAME,
    SEC_COMPLEMENTARY_FACT_DEFINITIONS,
    SEC_US_GAAP_REVENUE_ALIAS_DEFINITIONS,
    TRANSFORMATION_VERSION,
    SecFactDefinition,
    SecFactPeriodType,
    SecFilingMetadata,
    SecFundamentalFact,
    is_us_gaap_revenue_alias_tag,
    sec_fact_definitions,
)
from investment_analyst.providers.fundamentals.sec_filing_index import SecFilingIndex
from investment_analyst.providers.fundamentals.sec_raw_records import (
    aapl_sec_configuration,
)

_OBSERVATION_NAMESPACE = UUID("80bb1c78-73b5-5390-b3dd-6da82dcf8a2e")
GENERIC_TRANSFORMATION_VERSION = "sec-companyfacts-normalizer-v2"
IFRS_TRANSFORMATION_VERSION = "sec-companyfacts-normalizer-ifrs-v1"


class SecCompanyFactsNormalizationError(ValueError):
    """Base error for SEC Company Facts normalization."""


class MalformedSecCompanyFactsError(SecCompanyFactsNormalizationError):
    """Raised when a selected Company Facts structure is malformed."""


class ConflictingSecFactError(SecCompanyFactsNormalizationError):
    """Raised when one filing context contains contradictory selected values."""


@dataclass(frozen=True, slots=True)
class SecFactExtractionResult:
    """Immutable summary and selected facts from two SEC raw snapshots."""

    companyfacts_record_id: UUID
    submissions_record_id: UUID
    filings_indexed: int
    facts_examined: int
    facts_selected: int
    facts: tuple[SecFundamentalFact, ...]
    skipped_counts: Mapping[str, int]
    field_counts: Mapping[str, int]
    annual_count: int
    quarterly_count: int
    earliest_period_end: date | None
    latest_period_end: date | None
    traceability_verified: bool

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "skipped_counts",
            MappingProxyType(dict(sorted(self.skipped_counts.items()))),
        )
        object.__setattr__(
            self,
            "field_counts",
            MappingProxyType(dict(sorted(self.field_counts.items()))),
        )

    def to_json_dict(self) -> dict[str, object]:
        """Return an explicit JSON-compatible representation."""
        return {
            "companyfacts_record_id": str(self.companyfacts_record_id),
            "submissions_record_id": str(self.submissions_record_id),
            "filings_indexed": self.filings_indexed,
            "facts_examined": self.facts_examined,
            "facts_selected": self.facts_selected,
            "facts": [fact.to_json_dict() for fact in self.facts],
            "skipped_counts": dict(self.skipped_counts),
            "field_counts": dict(self.field_counts),
            "annual_count": self.annual_count,
            "quarterly_count": self.quarterly_count,
            "earliest_period_end": (
                self.earliest_period_end.isoformat() if self.earliest_period_end else None
            ),
            "latest_period_end": (
                self.latest_period_end.isoformat() if self.latest_period_end else None
            ),
            "traceability_verified": self.traceability_verified,
        }


@dataclass(frozen=True, slots=True)
class SecValidatedSnapshotPair:
    """Validated Company Facts + Submissions envelope and accession lookup for one cut."""

    configuration: SecAssetConfiguration
    companyfacts_record_id: UUID
    submissions_record_id: UUID
    document: Mapping[str, object]
    facts_mapping: Mapping[str, object]
    filing_index: SecFilingIndex
    filings_by_accession: Mapping[str, SecFilingMetadata]


def validate_sec_snapshot_pair(
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    *,
    configuration: SecAssetConfiguration | None = None,
) -> SecValidatedSnapshotPair:
    """Validate one Company Facts and Submissions RawRecord pair once for reuse."""
    resolved = configuration or aapl_sec_configuration()
    document = _validate_companyfacts_record(companyfacts_record, resolved)
    facts_mapping = _require_mapping(document.get("facts"), "document.facts")
    filing_index = SecFilingIndex.from_raw_record(submissions_record, resolved)
    filings_by_accession = MappingProxyType(
        {metadata.accession_number: metadata for metadata in filing_index.all()}
    )
    return SecValidatedSnapshotPair(
        configuration=resolved,
        companyfacts_record_id=companyfacts_record.record_id,
        submissions_record_id=submissions_record.record_id,
        document=document,
        facts_mapping=facts_mapping,
        filing_index=filing_index,
        filings_by_accession=filings_by_accession,
    )


class SecCompanyFactsNormalizer:
    """Extract selected corporate facts under one catalog-declared taxonomy."""

    def __init__(self, configuration: SecAssetConfiguration | None = None) -> None:
        self._configuration = configuration or aapl_sec_configuration()
        self._transformation_version = sec_transformation_version(self._configuration)

    @property
    def configuration(self) -> SecAssetConfiguration:
        """Return the immutable issuer configuration used by this normalizer."""
        return self._configuration

    @property
    def transformation_version(self) -> str:
        """Return the exact algorithm identity used for generated observations."""
        return self._transformation_version

    def validate_snapshot_pair(
        self,
        companyfacts_record: RawRecord,
        submissions_record: RawRecord,
    ) -> SecValidatedSnapshotPair:
        """Validate one `(companyfacts_record, submissions_record)` pair for reuse."""
        return validate_sec_snapshot_pair(
            companyfacts_record,
            submissions_record,
            configuration=self._configuration,
        )

    def extract(
        self,
        companyfacts_record: RawRecord,
        submissions_record: RawRecord,
        *,
        normalized_at: datetime,
    ) -> SecFactExtractionResult:
        """Select annual and discrete quarterly facts point-in-time."""
        normalized_at = _utc_datetime(normalized_at, "normalized_at")
        validated_pair = self.validate_snapshot_pair(companyfacts_record, submissions_record)
        return self.extract_from_validated_pair(
            companyfacts_record,
            submissions_record,
            normalized_at=normalized_at,
            validated_pair=validated_pair,
        )

    def extract_from_validated_pair(
        self,
        companyfacts_record: RawRecord,
        submissions_record: RawRecord,
        *,
        normalized_at: datetime,
        validated_pair: SecValidatedSnapshotPair,
    ) -> SecFactExtractionResult:
        """Select annual and discrete quarterly facts using a pre-validated snapshot pair."""
        normalized_at = _utc_datetime(normalized_at, "normalized_at")
        _assert_validated_pair(
            validated_pair,
            companyfacts_record=companyfacts_record,
            submissions_record=submissions_record,
            configuration=self._configuration,
        )
        taxonomy = self._configuration.accounting_standard.value
        taxonomy_facts = _require_mapping(
            validated_pair.facts_mapping.get(taxonomy),
            f"document.facts.{taxonomy}",
        )
        definitions = sec_fact_definitions(taxonomy)

        examined = 0
        skipped: Counter[str] = Counter()
        by_context: dict[tuple[object, ...], SecFundamentalFact] = {}

        for definition in definitions:
            delta_examined, tag_facts = _extract_definition_facts(
                taxonomy_facts,
                definition=definition,
                missing_concept_key=f"missing_concept:{definition.field_name}",
                missing_unit_key=f"missing_expected_unit:{definition.field_name}",
                filings_by_accession=validated_pair.filings_by_accession,
                companyfacts_record=companyfacts_record,
                submissions_record=submissions_record,
                configuration=self._configuration,
                normalized_at=normalized_at,
                skipped=skipped,
            )
            examined += delta_examined
            for candidate in tag_facts:
                by_context[_fact_context(candidate)] = candidate

        if taxonomy == SecAccountingStandard.US_GAAP.value:
            examined += _extract_us_gaap_revenue_aliases(
                taxonomy_facts=taxonomy_facts,
                validated_pair=validated_pair,
                companyfacts_record=companyfacts_record,
                submissions_record=submissions_record,
                configuration=self._configuration,
                normalized_at=normalized_at,
                skipped=skipped,
                by_context=by_context,
            )

        examined += _extract_complementary_facts(
            facts_mapping=validated_pair.facts_mapping,
            validated_pair=validated_pair,
            companyfacts_record=companyfacts_record,
            submissions_record=submissions_record,
            configuration=self._configuration,
            normalized_at=normalized_at,
            skipped=skipped,
            by_context=by_context,
        )

        facts = tuple(
            sorted(
                by_context.values(),
                key=lambda item: (
                    item.period_end,
                    item.frequency.value,
                    item.field_name,
                    item.acceptance_at,
                    item.accession_number,
                ),
            )
        )
        field_counts = {definition.field_name: 0 for definition in definitions}
        for fact in facts:
            field_counts[fact.field_name] += 1
        annual_count = sum(fact.frequency is DataFrequency.ANNUAL for fact in facts)
        quarterly_count = sum(fact.frequency is DataFrequency.QUARTERLY for fact in facts)
        period_ends = [fact.period_end for fact in facts]
        return SecFactExtractionResult(
            companyfacts_record_id=companyfacts_record.record_id,
            submissions_record_id=submissions_record.record_id,
            filings_indexed=len(validated_pair.filings_by_accession),
            facts_examined=examined,
            facts_selected=len(facts),
            facts=facts,
            skipped_counts=dict(skipped),
            field_counts=field_counts,
            annual_count=annual_count,
            quarterly_count=quarterly_count,
            earliest_period_end=min(period_ends) if period_ends else None,
            latest_period_end=max(period_ends) if period_ends else None,
            traceability_verified=True,
        )


def sec_fact_to_observation(
    fact: SecFundamentalFact,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    *,
    normalized_at: datetime,
    configuration: SecAssetConfiguration | None = None,
) -> NormalizedObservation:
    """Convert one selected SEC fact into a stable normalized observation."""
    resolved = configuration or aapl_sec_configuration()
    normalized_at = _utc_datetime(normalized_at, "normalized_at")
    validated_pair = validate_sec_snapshot_pair(
        companyfacts_record,
        submissions_record,
        configuration=resolved,
    )
    return sec_fact_to_observation_from_pair(
        fact,
        companyfacts_record,
        submissions_record,
        normalized_at=normalized_at,
        validated_pair=validated_pair,
        configuration=resolved,
    )


def sec_fact_to_observation_from_pair(
    fact: SecFundamentalFact,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    *,
    normalized_at: datetime,
    validated_pair: SecValidatedSnapshotPair,
    configuration: SecAssetConfiguration | None = None,
) -> NormalizedObservation:
    """Convert one selected SEC fact into an observation reusing a pre-validated pair."""
    resolved = configuration or aapl_sec_configuration()
    normalized_at = _utc_datetime(normalized_at, "normalized_at")
    _assert_validated_pair(
        validated_pair,
        companyfacts_record=companyfacts_record,
        submissions_record=submissions_record,
        configuration=resolved,
    )
    return _fact_to_observation(
        fact,
        companyfacts_record=companyfacts_record,
        submissions_record=submissions_record,
        normalized_at=normalized_at,
        configuration=resolved,
    )


def _fact_to_observation(
    fact: SecFundamentalFact,
    *,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    normalized_at: datetime,
    configuration: SecAssetConfiguration,
) -> NormalizedObservation:
    transformation_version = sec_fact_transformation_version(fact, configuration)
    resolved = configuration
    if fact.asset_id != resolved.asset_id:
        raise SecCompanyFactsNormalizationError("fact does not match the configured SEC asset")
    if fact.companyfacts_record_id != companyfacts_record.record_id:
        raise SecCompanyFactsNormalizationError(
            "fact does not reference the supplied Company Facts RawRecord"
        )
    if fact.submissions_record_id != submissions_record.record_id:
        raise SecCompanyFactsNormalizationError(
            "fact does not reference the supplied Submissions RawRecord"
        )
    if fact.acceptance_at > normalized_at:
        raise SecCompanyFactsNormalizationError(
            "normalized_at must not precede the filing acceptance time"
        )

    identity = json.dumps(
        {
            "source_id": resolved.companyfacts_source_id,
            "asset_id": fact.asset_id,
            "field_name": fact.field_name,
            "taxonomy": fact.taxonomy,
            "tag": fact.tag,
            "unit": fact.unit,
            "value": str(fact.value),
            "accession_number": fact.accession_number,
            "form": fact.form,
            "fiscal_year": fact.fiscal_year,
            "fiscal_period": fact.fiscal_period,
            "period_start": fact.period_start.isoformat() if fact.period_start else None,
            "period_end": fact.period_end.isoformat(),
            "acceptance_at": fact.acceptance_at.isoformat(),
            "transformation_version": transformation_version,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    record_key = json.dumps(
        {
            "accession_number": fact.accession_number,
            "taxonomy": fact.taxonomy,
            "tag": fact.tag,
            "unit": fact.unit,
            "period": fact.period_end.isoformat(),
            "form": fact.form,
            "fiscal_year": fact.fiscal_year,
            "fiscal_period": fact.fiscal_period,
            "companyfacts_record_id": str(companyfacts_record.record_id),
            "submissions_record_id": str(submissions_record.record_id),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return NormalizedObservation(
        observation_id=uuid5(_OBSERVATION_NAMESPACE, identity),
        raw_record_id=companyfacts_record.record_id,
        asset_id=resolved.asset_id,
        field_name=fact.field_name,
        value=fact.value,
        unit=fact.unit,
        frequency=fact.frequency,
        observed_at=_date_at_utc_midnight(fact.period_end),
        period_start=(
            _date_at_utc_midnight(fact.period_start) if fact.period_start is not None else None
        ),
        period_end=_date_at_utc_midnight(fact.period_end),
        available_at=fact.acceptance_at,
        normalized_at=normalized_at,
        source=SourceReference(
            source_id=resolved.companyfacts_source_id,
            record_key=record_key,
            retrieved_at=companyfacts_record.source.retrieved_at,
            raw_uri=companyfacts_record.source.raw_uri,
            checksum_sha256=companyfacts_record.source.checksum_sha256,
        ),
        quality=DataQuality.VALID,
        transformation_version=transformation_version,
    )


def _extract_us_gaap_revenue_aliases(
    *,
    taxonomy_facts: Mapping[str, object],
    validated_pair: SecValidatedSnapshotPair,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    configuration: SecAssetConfiguration,
    normalized_at: datetime,
    skipped: Counter[str],
    by_context: dict[tuple[object, ...], SecFundamentalFact],
) -> int:
    native_revenue_by_context = {
        _complementary_context(fact): fact
        for fact in by_context.values()
        if fact.field_name == REVENUE_FIELD_NAME
    }
    selected_alias_by_context: dict[tuple[object, ...], SecFundamentalFact] = {}
    examined = 0
    for definition in SEC_US_GAAP_REVENUE_ALIAS_DEFINITIONS:
        delta_examined, tag_facts = _extract_definition_facts(
            taxonomy_facts,
            definition=definition,
            missing_concept_key=f"missing_revenue_alias:{definition.tag}",
            missing_unit_key=f"missing_revenue_alias_unit:{definition.tag}",
            filings_by_accession=validated_pair.filings_by_accession,
            companyfacts_record=companyfacts_record,
            submissions_record=submissions_record,
            configuration=configuration,
            normalized_at=normalized_at,
            skipped=skipped,
        )
        examined += delta_examined
        for candidate in tag_facts:
            alias_context = _complementary_context(candidate)
            native = native_revenue_by_context.get(alias_context)
            if native is not None:
                if native.value != candidate.value:
                    skipped[f"conflicting_native_revenue:{definition.tag}"] += 1
                else:
                    skipped["revenue_alias_matches_native"] += 1
                continue
            prior_alias = selected_alias_by_context.get(alias_context)
            if prior_alias is not None:
                if prior_alias.value != candidate.value:
                    raise ConflictingSecFactError(
                        "contradictory values for SEC revenue alias context "
                        f"{candidate.accession_number} ({prior_alias.tag} vs {candidate.tag})"
                    )
                skipped["revenue_alias_equivalent_duplicate"] += 1
                continue
            selected_alias_by_context[alias_context] = candidate
            by_context[_fact_context(candidate)] = candidate
    return examined


def _extract_complementary_facts(
    *,
    facts_mapping: Mapping[str, object],
    validated_pair: SecValidatedSnapshotPair,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    configuration: SecAssetConfiguration,
    normalized_at: datetime,
    skipped: Counter[str],
    by_context: dict[tuple[object, ...], SecFundamentalFact],
) -> int:
    native_shares_by_context = {
        _complementary_context(fact): fact
        for fact in by_context.values()
        if fact.field_name == DEI_SHARES_FIELD_NAME
    }
    examined = 0
    for definition in SEC_COMPLEMENTARY_FACT_DEFINITIONS:
        complementary_raw = facts_mapping.get(definition.taxonomy)
        if complementary_raw is None:
            skipped[f"missing_complementary_concept:{definition.field_name}"] += 1
            continue
        complementary_facts = _require_mapping(
            complementary_raw,
            f"document.facts.{definition.taxonomy}",
        )
        delta_examined, tag_facts = _extract_definition_facts(
            complementary_facts,
            definition=definition,
            missing_concept_key=f"missing_complementary_concept:{definition.field_name}",
            missing_unit_key=f"missing_expected_unit:{definition.field_name}",
            filings_by_accession=validated_pair.filings_by_accession,
            companyfacts_record=companyfacts_record,
            submissions_record=submissions_record,
            configuration=configuration,
            normalized_at=normalized_at,
            skipped=skipped,
        )
        examined += delta_examined
        for candidate in tag_facts:
            native = native_shares_by_context.get(_complementary_context(candidate))
            if native is not None:
                if native.value != candidate.value:
                    skipped[f"conflicting_native_shares:{definition.field_name}"] += 1
                else:
                    skipped["complementary_matches_native"] += 1
                continue
            by_context[_fact_context(candidate)] = candidate
    return examined


def _extract_definition_facts(
    taxonomy_facts: Mapping[str, object],
    *,
    definition: SecFactDefinition,
    missing_concept_key: str,
    missing_unit_key: str,
    filings_by_accession: Mapping[str, SecFilingMetadata],
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    configuration: SecAssetConfiguration,
    normalized_at: datetime,
    skipped: Counter[str],
) -> tuple[int, list[SecFundamentalFact]]:
    unit_facts = _unit_fact_list(
        taxonomy_facts,
        definition=definition,
        missing_concept_key=missing_concept_key,
        missing_unit_key=missing_unit_key,
        skipped=skipped,
    )
    if unit_facts is None:
        return 0, []
    examined = 0
    seen_in_tag: dict[tuple[object, ...], SecFundamentalFact] = {}
    selected: list[SecFundamentalFact] = []
    for position, raw_fact in enumerate(unit_facts):
        examined += 1
        candidate, reason = _parse_candidate(
            definition,
            raw_fact,
            filings_by_accession,
            companyfacts_record,
            submissions_record,
            configuration,
            normalized_at=normalized_at,
            position=position,
        )
        if candidate is None:
            skipped[reason] += 1
            continue
        context = _fact_context(candidate)
        existing = seen_in_tag.get(context)
        if existing is not None:
            if existing.value != candidate.value:
                raise ConflictingSecFactError(
                    "contradictory values for SEC fact context "
                    f"{candidate.field_name} {candidate.accession_number}"
                )
            skipped["duplicate_identical"] += 1
            continue
        seen_in_tag[context] = candidate
        selected.append(candidate)
    return examined, selected


def _unit_fact_list(
    taxonomy_facts: Mapping[str, object],
    *,
    definition: SecFactDefinition,
    missing_concept_key: str,
    missing_unit_key: str,
    skipped: Counter[str],
) -> list[object] | None:
    concept = taxonomy_facts.get(definition.tag)
    if concept is None:
        skipped[missing_concept_key] += 1
        return None
    concept_mapping = _require_mapping(
        concept,
        f"document.facts.{definition.taxonomy}.{definition.tag}",
    )
    units = _require_mapping(
        concept_mapping.get("units"),
        f"document.facts.{definition.taxonomy}.{definition.tag}.units",
    )
    unit_facts = units.get(definition.unit)
    if unit_facts is None:
        skipped[missing_unit_key] += 1
        return None
    if not isinstance(unit_facts, list):
        raise MalformedSecCompanyFactsError(
            f"{definition.unit} facts for {definition.tag} must be a list"
        )
    return unit_facts


def _assert_validated_pair(
    validated_pair: SecValidatedSnapshotPair,
    *,
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    configuration: SecAssetConfiguration,
) -> None:
    if validated_pair.configuration != configuration:
        raise SecCompanyFactsNormalizationError(
            "validated snapshot pair does not match configured SEC asset"
        )
    if validated_pair.companyfacts_record_id != companyfacts_record.record_id:
        raise SecCompanyFactsNormalizationError(
            "fact or extraction does not reference the validated Company Facts RawRecord"
        )
    if validated_pair.submissions_record_id != submissions_record.record_id:
        raise SecCompanyFactsNormalizationError(
            "fact or extraction does not reference the validated Submissions RawRecord"
        )


def _parse_candidate(
    definition: SecFactDefinition,
    raw_fact: object,
    filings_by_accession: Mapping[str, SecFilingMetadata],
    companyfacts_record: RawRecord,
    submissions_record: RawRecord,
    configuration: SecAssetConfiguration,
    *,
    normalized_at: datetime,
    position: int,
) -> tuple[SecFundamentalFact | None, str]:
    fact = _require_mapping(raw_fact, f"{definition.tag}.{definition.unit}[{position}]")
    value = _parse_decimal(
        fact.get("val"),
        f"{definition.tag}.{definition.unit}[{position}].val",
    )
    accession = _require_string(fact.get("accn"), "accn")

    fiscal_year_value = fact.get("fy")
    if fiscal_year_value is None or (
        isinstance(fiscal_year_value, str) and not fiscal_year_value.strip()
    ):
        return None, "missing_fiscal_year"

    fiscal_year = _parse_year(fiscal_year_value)
    fiscal_period_value = fact.get("fp")
    if fiscal_period_value is None or (
        isinstance(fiscal_period_value, str) and not fiscal_period_value.strip()
    ):
        return None, "missing_fiscal_period"
    fiscal_period = _require_string(fiscal_period_value, "fp")
    form = _require_string(fact.get("form"), "form")
    filed_date = _parse_date(fact.get("filed"), "filed")
    period_end = _parse_date(fact.get("end"), "end")
    frame = _optional_string(fact.get("frame"), "frame")
    metadata = filings_by_accession.get(accession)
    if metadata is None:
        return None, "missing_filing_metadata"
    if metadata.form != form:
        return None, "form_mismatch"
    if metadata.filing_date != filed_date:
        return None, "filed_date_mismatch"
    if metadata.report_date != period_end:
        return None, "report_date_mismatch"
    if metadata.acceptance_at > normalized_at:
        return None, "future_acceptance"

    frequency = _frequency(
        form,
        fiscal_period,
        accounting_standard=configuration.accounting_standard,
    )
    if frequency is None:
        return None, "unsupported_fiscal_period"
    if definition.taxonomy == DEI_TAXONOMY and frequency is not DataFrequency.ANNUAL:
        return None, f"non_annual_complementary:{definition.field_name}"
    if definition.taxonomy == DEI_TAXONOMY and value <= 0:
        return None, f"non_positive_complementary:{definition.field_name}"

    period_start: date | None = None
    if definition.period_type is SecFactPeriodType.DURATION:
        if fact.get("start") is None:
            return None, "missing_period_start"
        period_start = _parse_date(fact.get("start"), "start")
        if period_start > period_end:
            return None, "inverted_period"
        duration_days = (period_end - period_start).days + 1
        if frequency is DataFrequency.ANNUAL and not 330 <= duration_days <= 400:
            return None, "non_annual_duration"
        if frequency is DataFrequency.QUARTERLY and not 70 <= duration_days <= 110:
            return None, "non_discrete_quarter_duration"
    elif fact.get("start") is not None:
        return None, "unexpected_period_start"

    return (
        SecFundamentalFact(
            asset_id=configuration.asset_id,
            companyfacts_record_id=companyfacts_record.record_id,
            submissions_record_id=submissions_record.record_id,
            field_name=definition.field_name,
            taxonomy=definition.taxonomy,
            tag=definition.tag,
            unit=definition.unit,
            value=value,
            accession_number=accession,
            form=form,
            fiscal_year=fiscal_year,
            fiscal_period=fiscal_period,
            period_start=period_start,
            period_end=period_end,
            filed_date=filed_date,
            acceptance_at=metadata.acceptance_at,
            frequency=frequency,
            frame=frame,
            quality=DataQuality.VALID,
        ),
        "",
    )


def _validate_companyfacts_record(
    record: RawRecord,
    configuration: SecAssetConfiguration,
) -> Mapping[str, object]:
    if record.asset_id != configuration.asset_id:
        raise MalformedSecCompanyFactsError(
            "Company Facts RawRecord must match the configured asset"
        )
    if record.source.source_id != configuration.companyfacts_source_id:
        raise MalformedSecCompanyFactsError("Company Facts RawRecord has an unexpected source")
    if record.schema_version != COMPANYFACTS_SCHEMA_VERSION:
        raise MalformedSecCompanyFactsError("Company Facts RawRecord has an unexpected schema")
    payload = _require_mapping(record.payload, "payload")
    required = {"document_type", "cik", "entity_name", "document"}
    if not required.issubset(payload):
        raise MalformedSecCompanyFactsError("Company Facts payload is missing required fields")
    if payload["document_type"] != "company_facts":
        raise MalformedSecCompanyFactsError("document_type must be company_facts")
    if _normalize_cik(payload["cik"]) != configuration.cik:
        raise MalformedSecCompanyFactsError(
            "Company Facts CIK does not match the configured issuer"
        )
    payload_entity_name = _require_string(payload["entity_name"], "entity_name")
    document = _require_mapping(payload["document"], "document")
    if _normalize_cik(document.get("cik")) != configuration.cik:
        raise MalformedSecCompanyFactsError(
            "Company Facts document CIK does not match the configured issuer"
        )
    entity_name = _require_string(document.get("entityName"), "document.entityName")
    if entity_name.casefold() != payload_entity_name.casefold():
        raise MalformedSecCompanyFactsError(
            "Company Facts payload and document entity names are inconsistent"
        )
    if not isinstance(document.get("facts"), Mapping):
        raise MalformedSecCompanyFactsError("document.facts must be an object")
    return document


def sec_transformation_version(configuration: SecAssetConfiguration) -> str:
    """Preserve Apple observation IDs while versioning the generic algorithm."""
    if configuration.asset_id == ASSET_ID:
        return TRANSFORMATION_VERSION
    if configuration.accounting_standard is SecAccountingStandard.IFRS:
        return IFRS_TRANSFORMATION_VERSION
    return GENERIC_TRANSFORMATION_VERSION


def sec_fundamental_query_transformation_versions(
    configuration: SecAssetConfiguration,
) -> tuple[str, ...]:
    """Return the exact observation versions accepted by core PIT and refresh readers."""
    base_version = sec_transformation_version(configuration)
    if configuration.accounting_standard is SecAccountingStandard.US_GAAP:
        return (base_version, REVENUE_ALIAS_TRANSFORMATION_VERSION)
    return (base_version,)


def sec_expected_observation_transformation_version(
    *,
    taxonomy: str,
    field_name: str,
    tag: str,
    configuration: SecAssetConfiguration,
) -> str:
    """Return the sole valid transformation version for one observation identity tuple."""
    if taxonomy == DEI_TAXONOMY:
        if field_name != DEI_SHARES_FIELD_NAME:
            raise SecCompanyFactsNormalizationError(
                "SEC DEI observation must be shares outstanding"
            )
        return DEI_SHARES_TRANSFORMATION_VERSION
    if taxonomy != configuration.accounting_standard.value:
        raise SecCompanyFactsNormalizationError(
            "SEC observation taxonomy does not match its configured issuer"
        )
    if is_us_gaap_revenue_alias_tag(
        taxonomy=taxonomy,
        field_name=field_name,
        tag=tag,
    ):
        return REVENUE_ALIAS_TRANSFORMATION_VERSION
    return sec_transformation_version(configuration)


def sec_fact_transformation_version(
    fact: SecFundamentalFact,
    configuration: SecAssetConfiguration,
) -> str:
    """Version native, DEI complementary, and US GAAP revenue alias facts explicitly."""
    return sec_expected_observation_transformation_version(
        taxonomy=fact.taxonomy,
        field_name=fact.field_name,
        tag=fact.tag,
        configuration=configuration,
    )


def _fact_context(fact: SecFundamentalFact) -> tuple[object, ...]:
    return (
        fact.field_name,
        fact.taxonomy,
        fact.tag,
        fact.unit,
        fact.accession_number,
        fact.period_start,
        fact.period_end,
        fact.form,
        fact.fiscal_year,
        fact.fiscal_period,
        fact.acceptance_at,
    )


def _complementary_context(fact: SecFundamentalFact) -> tuple[object, ...]:
    """Identify one filing context independently of the source taxonomy and tag."""
    return (
        fact.field_name,
        fact.unit,
        fact.accession_number,
        fact.period_start,
        fact.period_end,
        fact.form,
        fact.fiscal_year,
        fact.fiscal_period,
        fact.acceptance_at,
    )


def _frequency(
    form: str,
    fiscal_period: str,
    *,
    accounting_standard: SecAccountingStandard,
) -> DataFrequency | None:
    if (
        accounting_standard is SecAccountingStandard.IFRS
        and form in {"20-F", "20-F/A", "40-F", "40-F/A"}
        and fiscal_period == "FY"
    ):
        return DataFrequency.ANNUAL
    if accounting_standard is not SecAccountingStandard.US_GAAP:
        return None
    if form in {"10-K", "10-K/A"} and fiscal_period == "FY":
        return DataFrequency.ANNUAL
    if form in {"10-Q", "10-Q/A"} and fiscal_period in {"Q1", "Q2", "Q3"}:
        return DataFrequency.QUARTERLY
    return None


def _require_mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise MalformedSecCompanyFactsError(f"{field_name} must be an object")
    return value


def _require_string(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MalformedSecCompanyFactsError(f"{field_name} must be a non-empty string")
    return value.strip()


def _optional_string(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _require_string(value, field_name)


def _parse_decimal(value: object, field_name: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise MalformedSecCompanyFactsError(f"{field_name} must not be float or bool")
    if not isinstance(value, (str, int, Decimal)):
        raise MalformedSecCompanyFactsError(f"{field_name} must be a decimal string")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as error:
        raise MalformedSecCompanyFactsError(f"{field_name} is not a valid Decimal") from error
    if not parsed.is_finite():
        raise MalformedSecCompanyFactsError(f"{field_name} must be finite")
    return parsed


def _parse_year(value: object) -> int:
    if isinstance(value, bool):
        raise MalformedSecCompanyFactsError("fy must be an integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and value.strip().isdecimal():
        result = int(value.strip())
    else:
        raise MalformedSecCompanyFactsError("fy must be an integer")
    if not 1900 <= result <= 10000:
        raise MalformedSecCompanyFactsError("fy is outside the accepted range")
    return result


def _parse_date(value: object, field_name: str) -> date:
    text = _require_string(value, field_name)
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise MalformedSecCompanyFactsError(f"{field_name} must be an ISO date") from error


def _normalize_cik(value: object) -> str:
    if isinstance(value, bool):
        raise MalformedSecCompanyFactsError("CIK must be numeric text")
    if isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise MalformedSecCompanyFactsError("CIK must be numeric text")
    if not text.isdecimal() or len(text) > 10:
        raise MalformedSecCompanyFactsError("CIK must contain at most ten digits")
    return text.zfill(10)


def _utc_datetime(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise SecCompanyFactsNormalizationError(f"{field_name} must include timezone information")
    return value.astimezone(UTC)


def _date_at_utc_midnight(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=UTC)
