import pytest

from application.compliance.models import EligibilityResult, EligibilityBlockingReason


@pytest.mark.parametrize(('decision', 'reasons', 'expected'), [
    ('ELIGIBLE', [], 'eligible'),
    ('UNCONFIGURED', [], 'unconfigured'),
    ('INELIGIBLE', [], 'ineligible'),
    ('INELIGIBLE', [EligibilityBlockingReason('REQUIREMENTS_UNCONFIGURED')], 'ineligible'),
    ('INELIGIBLE', [EligibilityBlockingReason('COMPLIANCE_MISSING', 'CDL')], 'ineligible:CDL'),
])
def test_summary_uses_decision_and_handles_empty_collections(monkeypatch, decision, reasons, expected):
    import api.routers.drivers as router
    result = EligibilityResult(eligible=decision == 'ELIGIBLE', decision=decision,
                               blocking_item_types=[], blocking_reasons=reasons)
    monkeypatch.setattr(router, 'get_dispatch_eligibility', lambda driver_id: result)
    assert router._eligibility_summary(1) == expected
