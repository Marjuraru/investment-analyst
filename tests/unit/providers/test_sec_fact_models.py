"""Tests for strict selected SEC fact models."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from investment_analyst.core.models import DataFrequency, DataQuality
from investment_analyst.providers.fundamentals.sec_fact_models import (
    ASSET_ID,
    DEI_SHARES_FIELD_NAME,
    DEI_TAXONOMY,
    REVENUE_ALIAS_TRANSFORMATION_VERSION,
    REVENUE_FIELD_NAME,
    SEC_COMPLEMENTARY_FACT_DEFINITIONS,
    SEC_DEI_SHARES_FACT_DEFINITION,
    SEC_FACT_DEFINITIONS,
    SEC_IFRS_FACT_DEFINITIONS,
    SEC_IFRS_NORMALIZED_FACT_DEFINITIONS,
    SEC_NORMALIZED_FACT_DEFINITIONS,
    SEC_RESEARCH_FACT_DEFINITIONS,
    SEC_US_GAAP_REVENUE_ALIAS_DEFINITIONS,
    SEC_US_GAAP_REVENUE_ALIAS_TAGS,
    SecFactPeriodType,
    SecFilingMetadata,
    SecFundamentalFact,
    get_sec_fact_definition,
    is_us_gaap_revenue_alias_tag,
    resolve_sec_fact_definition,
    sec_fact_definitions,
)

ACCEPTED_AT = datetime(2026, 1, 30, 21, tzinfo=UTC)


def _fact(**overrides: object) -> SecFundamentalFact:
    values: dict[str, object] = {
        "asset_id": ASSET_ID,
        "companyfacts_record_id": uuid4(),
        "submissions_record_id": uuid4(),
        "field_name": "fundamental.revenue",
        "taxonomy": "us-gaap",
        "tag": "RevenueFromContractWithCustomerExcludingAssessedTax",
        "unit": "USD",
        "value": Decimal("1000.25"),
        "accession_number": "0000320193-26-000001",
        "form": "10-K",
        "fiscal_year": 2025,
        "fiscal_period": "FY",
        "period_start": date(2025, 1, 1),
        "period_end": date(2025, 12, 31),
        "filed_date": date(2026, 1, 30),
        "acceptance_at": ACCEPTED_AT,
        "frequency": DataFrequency.ANNUAL,
        "quality": DataQuality.VALID,
    }
    values.update(overrides)
    return SecFundamentalFact.model_validate(values)


def test_five_exact_fact_definitions() -> None:
    assert [
        (item.field_name, item.taxonomy, item.tag, item.unit) for item in SEC_FACT_DEFINITIONS
    ] == [
        (
            "fundamental.revenue",
            "us-gaap",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "USD",
        ),
        ("fundamental.net_income", "us-gaap", "NetIncomeLoss", "USD"),
        ("fundamental.assets", "us-gaap", "Assets", "USD"),
        ("fundamental.liabilities", "us-gaap", "Liabilities", "USD"),
        (
            "fundamental.stockholders_equity",
            "us-gaap",
            "StockholdersEquity",
            "USD",
        ),
    ]


def test_research_fact_catalog_is_additive_and_has_unique_fields_and_tags() -> None:
    assert [item.field_name for item in SEC_RESEARCH_FACT_DEFINITIONS] == [
        "fundamental.diluted_earnings_per_share",
        "fundamental.weighted_average_diluted_shares",
        "fundamental.shares_outstanding",
        "fundamental.gross_profit",
        "fundamental.operating_income",
        "fundamental.depreciation_and_amortization",
        "fundamental.operating_cash_flow",
        "fundamental.capital_expenditures",
        "fundamental.share_based_compensation",
        "fundamental.dividends_paid",
        "fundamental.share_repurchases",
        "fundamental.research_and_development",
        "fundamental.selling_general_and_administrative",
        "fundamental.cash_and_cash_equivalents",
        "fundamental.current_assets",
        "fundamental.current_liabilities",
        "fundamental.inventory",
        "fundamental.accounts_receivable",
        "fundamental.accounts_payable",
        "fundamental.long_term_debt_current",
        "fundamental.long_term_debt_noncurrent",
        "fundamental.marketable_securities_current",
        "fundamental.marketable_securities_noncurrent",
        "fundamental.commercial_paper",
        "fundamental.interest_expense",
        "fundamental.income_before_tax",
        "fundamental.income_tax_expense",
        "fundamental.property_plant_and_equipment_net",
        "fundamental.operating_lease_liability_current",
        "fundamental.operating_lease_liability_noncurrent",
        "fundamental.finance_lease_liability_current",
        "fundamental.finance_lease_liability_noncurrent",
    ]
    fields = [item.field_name for item in SEC_NORMALIZED_FACT_DEFINITIONS]
    tags = [item.tag for item in SEC_NORMALIZED_FACT_DEFINITIONS]
    assert SEC_NORMALIZED_FACT_DEFINITIONS[: len(SEC_FACT_DEFINITIONS)] == SEC_FACT_DEFINITIONS
    assert len(fields) == len(set(fields))
    assert len(tags) == len(set(tags))


def test_ifrs_profile_maps_only_explicit_comparable_concepts() -> None:
    assert [
        (item.field_name, item.taxonomy, item.tag, item.unit) for item in SEC_IFRS_FACT_DEFINITIONS
    ] == [
        ("fundamental.revenue", "ifrs-full", "Revenue", "USD"),
        ("fundamental.net_income", "ifrs-full", "ProfitLoss", "USD"),
        ("fundamental.assets", "ifrs-full", "Assets", "USD"),
        ("fundamental.liabilities", "ifrs-full", "Liabilities", "USD"),
        (
            "fundamental.stockholders_equity",
            "ifrs-full",
            "EquityAttributableToOwnersOfParent",
            "USD",
        ),
    ]
    assert (
        get_sec_fact_definition(
            "fundamental.operating_cash_flow",
            taxonomy="ifrs-full",
        ).tag
        == "CashFlowsFromUsedInOperatingActivities"
    )
    assert (
        get_sec_fact_definition(
            "fundamental.depreciation_and_amortization",
            taxonomy="ifrs-full",
        ).tag
        == "DepreciationAndAmortisationExpense"
    )
    assert len({item.field_name for item in SEC_IFRS_NORMALIZED_FACT_DEFINITIONS}) == len(
        SEC_IFRS_NORMALIZED_FACT_DEFINITIONS
    )

    fact = _fact(
        taxonomy="ifrs-full",
        tag="Revenue",
        form="20-F",
    )
    assert fact.period_type.value == "duration"


@pytest.mark.parametrize("value", [True, 1.25])
def test_fact_rejects_bool_and_float(value: object) -> None:
    with pytest.raises(ValidationError, match="float or bool"):
        _fact(value=value)


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity")])
def test_fact_rejects_non_finite_decimal(value: Decimal) -> None:
    with pytest.raises(ValidationError, match="finite"):
        _fact(value=value)


def test_duration_requires_start_and_rejects_inverted_period() -> None:
    with pytest.raises(ValidationError, match="require period_start"):
        _fact(period_start=None)
    with pytest.raises(ValidationError, match="period_start"):
        _fact(period_start=date(2026, 1, 1))


def test_instant_fact_rejects_start() -> None:
    with pytest.raises(ValidationError, match="must not define period_start"):
        _fact(
            field_name="fundamental.assets",
            tag="Assets",
            period_start=date(2025, 1, 1),
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("unit", "EUR", "field definition"),
        ("frequency", DataFrequency.DAY_1, "quarterly or annual"),
    ],
)
def test_fact_rejects_scope_violations(field: str, value: object, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _fact(**{field: value})


def test_fact_identity_supports_another_configured_equity() -> None:
    assert _fact(asset_id="equity:us:amd").asset_id == "equity:us:amd"


def test_non_currency_fact_requires_its_exact_declared_unit() -> None:
    diluted_eps = _fact(
        field_name="fundamental.diluted_earnings_per_share",
        tag="EarningsPerShareDiluted",
        unit="USD/shares",
        value="2.01",
    )

    assert diluted_eps.unit == "USD/shares"
    with pytest.raises(ValidationError, match="field definition"):
        _fact(
            field_name="fundamental.diluted_earnings_per_share",
            tag="EarningsPerShareDiluted",
            unit="USD",
        )


def test_filing_metadata_amendment_and_timezone_validation() -> None:
    amended = SecFilingMetadata(
        accession_number="0000320193-26-000003",
        form="10-Q/A",
        filing_date=date(2026, 5, 1),
        report_date=date(2026, 3, 31),
        acceptance_at=datetime(2026, 5, 1, 20, tzinfo=UTC),
        primary_document="aapl-20260331x10qa.htm",
        is_amendment=True,
    )
    assert amended.is_amendment is True
    with pytest.raises(ValidationError, match="is_amendment"):
        SecFilingMetadata(**{**amended.model_dump(), "is_amendment": False})
    with pytest.raises(ValidationError, match="timezone"):
        SecFilingMetadata(**{**amended.model_dump(), "acceptance_at": datetime(2026, 5, 1)})


def test_fact_serialization_is_json_compatible() -> None:
    payload = _fact().to_json_dict()
    assert payload["value"] == "1000.25"
    assert payload["acceptance_at"] == "2026-01-30T21:00:00+00:00"
    assert _fact().model_dump_json()


def _dei_fact(**overrides: object) -> SecFundamentalFact:
    values: dict[str, object] = {
        "asset_id": ASSET_ID,
        "companyfacts_record_id": uuid4(),
        "submissions_record_id": uuid4(),
        "field_name": DEI_SHARES_FIELD_NAME,
        "taxonomy": DEI_TAXONOMY,
        "tag": "EntityCommonStockSharesOutstanding",
        "unit": "shares",
        "value": Decimal("253715190"),
        "accession_number": "0001410578-25-001056",
        "form": "20-F",
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "period_start": None,
        "period_end": date(2024, 12, 31),
        "filed_date": date(2025, 2, 20),
        "acceptance_at": datetime(2025, 2, 20, 21, tzinfo=UTC),
        "frequency": DataFrequency.ANNUAL,
        "quality": DataQuality.VALID,
    }
    values.update(overrides)
    return SecFundamentalFact.model_validate(values)


def test_dei_shares_definition_is_complementary_and_not_an_accounting_standard() -> None:
    definition = SEC_DEI_SHARES_FACT_DEFINITION

    assert (
        definition.field_name,
        definition.taxonomy,
        definition.tag,
        definition.unit,
        definition.period_type,
    ) == (
        DEI_SHARES_FIELD_NAME,
        "dei",
        "EntityCommonStockSharesOutstanding",
        "shares",
        SecFactPeriodType.INSTANT,
    )
    assert (definition,) == SEC_COMPLEMENTARY_FACT_DEFINITIONS
    assert get_sec_fact_definition(DEI_SHARES_FIELD_NAME, taxonomy=DEI_TAXONOMY) == definition
    with pytest.raises(ValueError, match="unsupported SEC accounting taxonomy: dei"):
        sec_fact_definitions(DEI_TAXONOMY)


def test_dei_share_fact_is_annual_instant_and_uses_exact_decimal() -> None:
    fact = _dei_fact(asset_id="equity:us:tsm")

    assert fact.asset_id == "equity:us:tsm"
    assert fact.value == Decimal("253715190")
    assert fact.period_type is SecFactPeriodType.INSTANT
    assert fact.taxonomy == DEI_TAXONOMY


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"frequency": DataFrequency.QUARTERLY}, "DEI shares facts must be annual"),
        ({"tag": "NumberOfSharesOutstanding"}, "taxonomy and tag"),
        ({"unit": "USD"}, "unit"),
        ({"period_start": date(2024, 1, 1)}, "instant facts"),
        ({"field_name": "fundamental.revenue"}, "field_name and taxonomy"),
        ({"value": Decimal("0")}, "must be positive"),
        ({"value": Decimal("-1")}, "must be positive"),
    ],
)
def test_dei_share_fact_rejects_scope_violations(
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        _dei_fact(**overrides)


def test_us_gaap_revenue_alias_definitions_are_closed_and_preserve_native_core() -> None:
    assert REVENUE_ALIAS_TRANSFORMATION_VERSION == "sec-us-gaap-revenue-alias-v1"
    assert [
        (item.field_name, item.taxonomy, item.tag, item.unit, item.period_type)
        for item in SEC_US_GAAP_REVENUE_ALIAS_DEFINITIONS
    ] == [
        (REVENUE_FIELD_NAME, "us-gaap", "Revenues", "USD", SecFactPeriodType.DURATION),
        (REVENUE_FIELD_NAME, "us-gaap", "SalesRevenueNet", "USD", SecFactPeriodType.DURATION),
    ]
    assert frozenset({"Revenues", "SalesRevenueNet"}) == SEC_US_GAAP_REVENUE_ALIAS_TAGS
    assert get_sec_fact_definition(REVENUE_FIELD_NAME, taxonomy="us-gaap").tag == (
        "RevenueFromContractWithCustomerExcludingAssessedTax"
    )
    resolved_revenues = resolve_sec_fact_definition(
        REVENUE_FIELD_NAME, taxonomy="us-gaap", tag="Revenues"
    )
    assert resolved_revenues.tag == "Revenues"
    assert (
        resolve_sec_fact_definition(
            REVENUE_FIELD_NAME, taxonomy="us-gaap", tag="SalesRevenueNet"
        ).tag
        == "SalesRevenueNet"
    )
    assert is_us_gaap_revenue_alias_tag(
        taxonomy="us-gaap",
        field_name=REVENUE_FIELD_NAME,
        tag="Revenues",
    )
    assert not is_us_gaap_revenue_alias_tag(
        taxonomy="ifrs-full",
        field_name=REVENUE_FIELD_NAME,
        tag="Revenues",
    )
    assert not is_us_gaap_revenue_alias_tag(
        taxonomy="us-gaap",
        field_name="fundamental.net_income",
        tag="Revenues",
    )


@pytest.mark.parametrize("alias_tag", ["Revenues", "SalesRevenueNet"])
def test_us_gaap_revenue_alias_fact_validates_duration_usd_shape(alias_tag: str) -> None:
    fact = _fact(tag=alias_tag)
    assert fact.field_name == REVENUE_FIELD_NAME
    assert fact.tag == alias_tag
    assert fact.period_type is SecFactPeriodType.DURATION


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"field_name": "fundamental.net_income", "tag": "Revenues"}, "taxonomy and tag"),
        ({"taxonomy": "ifrs-full", "tag": "Revenues"}, "taxonomy and tag"),
        ({"tag": "TotalRevenues"}, "taxonomy and tag"),
        ({"tag": "Revenues", "unit": "EUR"}, "unit"),
        ({"tag": "Revenues", "period_start": None}, "duration facts require period_start"),
    ],
)
def test_us_gaap_revenue_alias_fact_rejects_out_of_contract_inputs(
    overrides: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        _fact(**overrides)
