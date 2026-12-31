import pytest

from scripts.smith_vm.audit import classify, require


def outcome(**checks):
    return dict(exit=int("failed" in checks.values()), outcomes=checks)


def cases(prior, base=None, final=None):
    return classify(
        {"FAIL_TO_PASS": ["fixed"], "PASS_TO_PASS": ["old"]},
        dict(base=base or outcome(fixed="failed", old="passed"),
             prior=prior, final=final or outcome(fixed="passed", old="passed")))


@pytest.mark.parametrize("failed,regressed", [(True, False), (False, True), (True, True)])
def test_distinguish_remaining_defects_from_regressions(failed, regressed):
    result = cases(outcome(fixed="failed" if failed else "passed", old="failed" if regressed else "passed"))
    assert result["status"] == "correction"
    assert result["prior_unfixed"] == int(failed)
    assert result["prior_regressions"] == int(regressed)


def test_complete_non_correction_differs_from_unverified():
    failed = outcome(fixed="failed", old="passed")
    assert cases(failed, final=failed)["status"] == "not_qualified"
    assert cases(outcome(fixed="passed", old="passed"))["status"] == "not_qualified"
    assert cases(outcome(fixed="failed", old="skipped"))["status"] == "unverified"
    drift = outcome(fixed="failed", old="failed")
    assert cases(drift, base=drift)["status"] == "unverified"
    assert cases(drift, base=drift)["prior_regressions"] == 0
    assert cases(failed, base=outcome(fixed="failed", old="passed", extra="failed"))["status"] == "unverified"
    with pytest.raises(ValueError):
        require(False)
