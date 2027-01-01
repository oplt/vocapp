from app.domain.answer_checking import any_answer_matches, normalize_answer


def test_unicode_answer_checking_uses_canonical_form() -> None:
    assert normalize_answer("  ÉCOLE ") == "école"
    assert any_answer_matches("E\u0301cole", ["ÉCOLE"])


def test_answer_checking_rejects_different_text() -> None:
    assert not any_answer_matches("wrong", ["ÉCOLE", "éducation"])
