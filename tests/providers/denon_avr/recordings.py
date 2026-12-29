"""Recorded receivers (fixtures/denonavr), served over a fake network."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import Mapping

FIXTURES = Path(__file__).parent / "fixtures" / "denonavr"

# the AppCommand.xml requests of the library, told apart by a command only they have
APP_COMMANDS = (
    ("GetFriendlyName", "setup"),
    ("GetAllZoneSource", "update"),
    ("GetSurroundModeStatus", "update-soundmode"),
    ("GetToneControl", "update-tonecontrol"),
)


def recorded(name: str) -> str:
    """
    Return a recorded answer.

    :param name: The name of the file, without its extension.
    """
    return (FIXTURES / f"{name}.xml").read_text(encoding="utf-8")


def with_values(page: str, **values: str) -> str:
    """
    Return a status page with other values, as the receiver would send it in another state.

    :param page: The recorded page.
    :param values: The value of each tag to change, such as MasterVolume="-30.0".
    """
    for tag, value in values.items():
        page, found = re.subn(
            rf"(<{tag}><value>)[^<]*(</value></{tag}>)", rf"\g<1>{value}\g<2>", page
        )
        assert found == 1, f"{tag} is not on the page once"
    return page


def network(
    model: str, pages: Mapping[str, str] | None = None, asked: list[str] | None = None
) -> httpx.MockTransport:
    """
    Return a network with one recorded receiver on it.

    A page that is not recorded is answered with 404.

    :param model: The model, as its files are named.
    :param pages: Answers that take the place of the recorded ones, by the name of the page.
    :param asked: Collects the path of every request.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(request.url.raw_path.decode())
        page = request.url.path.rsplit("/", 1)[-1].removesuffix(".xml")
        if pages is not None and page in pages:
            return httpx.Response(200, text=pages[page])
        if page == "AppCommand":
            body = request.read().decode()
            page += next((f"-{name}" for command, name in APP_COMMANDS if command in body), "")
        if request.url.port == 8080:
            page += "-8080"
        if not (FIXTURES / f"{model}-{page}.xml").exists():
            return httpx.Response(404)
        return httpx.Response(200, text=recorded(f"{model}-{page}"))

    return httpx.MockTransport(answer)
