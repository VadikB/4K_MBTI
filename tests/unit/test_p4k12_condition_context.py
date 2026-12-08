"""Controls for conditions attached to a literal citation in preparation 1.4."""

import pytest

from Api import m5_specialist_fact_context as context


@pytest.mark.parametrize(("first", "second", "quote"), [
    pytest.param("Речной буй можно хранить на складской площадке.",
                 "Речной буй требуется хранить на складской площадке.",
                 "на складской площадке", id="permission-and-obligation"),
    pytest.param("Сигнал отправляют по внутреннему каналу.",
                 "Сигнал отправляют по внутреннему каналу после согласования выпуска.",
                 "по внутреннему каналу", id="approval-prerequisite"),
    pytest.param("Маяк проверяют по журналу выезда, однако лишь до 21:00.",
                 "Маяк проверяют по журналу выезда, однако лишь до 22:00.",
                 "по журналу выезда", id="cutoff-after-contrast"),
])
def test_bound_claim_preserves_attached_conditions_in_both_directions(first, second, quote):
    left = context.fact_scopes(first, quote)
    right = context.fact_scopes(second, quote)
    assert context.compatible_fact_scopes(left, right)
    for source, material in ((left, right), (right, left)):
        assert context.compatible_fact_scopes(source, source, same_claim=True)
        assert not context.compatible_fact_scopes(source, material, same_claim=True)


@pytest.mark.parametrize(("source", "material"), [
    pytest.param("Маяк проверяют по журналу выезда, но катер осматривает другая смена.",
                 "Маяк проверяют по журналу выезда.", id="independent-contrast"),
    pytest.param("Маяк проверяют по журналу выезда.",
                 "Маяк проверяют по журналу выезда после взвешивания груза.", id="ordinary-sequence"),
    pytest.param("Маяк проверяют по журналу выезда не позже 21:00.",
                 "Маяк проверяют по журналу выезда, однако не позднее 21:00.", id="equivalent-cutoff"),
])
def test_bound_claim_keeps_supported_context_variants(source, material):
    quote = "по журналу выезда"
    assert context.compatible_fact_scopes(context.fact_scopes(source, quote), context.fact_scopes(material, quote),
                                         same_claim=True)
