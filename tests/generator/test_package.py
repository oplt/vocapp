def test_generator_package_is_importable() -> None:
    import vocab_generator

    assert vocab_generator.__name__ == "vocab_generator"
