def detect_language(text):
    """Guess he / ru / en / other from letter shares; "" when the text has no letters.

    shortcut: any Latin text counts as English, so a French or German review is tagged "en";
    upgrade only if such reviews appear (the owner can correct `language` in the admin).
    The migration 0004 holds an inline copy of this function; keep them in step.
    """
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return ""
    for code, test in (
        ("he", lambda c: "\u0590" <= c <= "\u05ff"),
        ("ru", lambda c: "\u0400" <= c <= "\u04ff"),
        ("en", lambda c: c.isascii()),
    ):
        if sum(map(test, letters)) / len(letters) >= 0.5:
            return code
    return "other"
