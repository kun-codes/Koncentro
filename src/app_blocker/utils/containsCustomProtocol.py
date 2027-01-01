from re import IGNORECASE, compile

# URI schemes such as steam://, heroic:// need protocol specific handling and
# would take a lot of effort to handle so just exclude them from the list of apps which
# will be shown to the user
_PROTOCOL_URL_PATTERN = compile(r"(?<![a-z0-9+.-])(?P<scheme>[a-z][a-z0-9+.-]*)://", IGNORECASE)
_STANDARD_SCHEMES = frozenset({"file", "http", "https"})


def contains_custom_protocol(text: str) -> bool:
    return any(
        match.group("scheme").casefold() not in _STANDARD_SCHEMES for match in _PROTOCOL_URL_PATTERN.finditer(text)
    )
