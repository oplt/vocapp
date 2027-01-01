import flet as ft

from app.config import APP_TAGLINE, APP_TITLE


def build_shell() -> ft.SafeArea:
    """Build the minimal application shell shown at startup."""
    return ft.SafeArea(
        content=ft.Container(
            alignment=ft.Alignment.CENTER,
            padding=24,
            content=ft.Column(
                controls=[
                    ft.Text(
                        APP_TITLE,
                        size=28,
                        weight=ft.FontWeight.BOLD,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Text(APP_TAGLINE, size=16, text_align=ft.TextAlign.CENTER),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
        ),
        expand=True,
    )


def main(page: ft.Page) -> None:
    page.title = APP_TITLE
    page.theme_mode = ft.ThemeMode.SYSTEM
    page.add(build_shell())


if __name__ == "__main__":
    ft.run(main)
