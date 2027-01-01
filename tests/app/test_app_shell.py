import flet as ft

from app.config import APP_TAGLINE, APP_TITLE
from app.main import build_shell


def test_build_shell_contains_title_and_tagline() -> None:
    shell = build_shell()

    assert isinstance(shell, ft.SafeArea)
    assert isinstance(shell.content, ft.Container)
    column = shell.content.content
    assert isinstance(column, ft.Column)
    texts = [control.value for control in column.controls if isinstance(control, ft.Text)]
    assert texts == [APP_TITLE, APP_TAGLINE]
