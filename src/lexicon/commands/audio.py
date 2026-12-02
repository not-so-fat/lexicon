"""``lexicon audio``: transcribe audio or video recordings into the vault."""

from __future__ import annotations

from lexicon.commands import capture as capture_cmd
from lexicon.plugins import audio as plugin
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "audio", help="Transcribe audio or video recordings into the vault."
    )
    nested = parser.add_subparsers(dest="audio_command", metavar="audio-command")
    nested.required = True
    transcribe = nested.add_parser(
        "transcribe", help="Transcribe FILE into Sources/Transcripts/Manual/."
    )
    transcribe.add_argument(
        "file", help="Audio or video file (e.g. a phone MP4)."
    )
    transcribe.add_argument("--title", required=True, help="Note title.")
    transcribe.add_argument(
        "--area", required=True, help="Area hint stored on the note."
    )
    transcribe.add_argument(
        "--language", default=None,
        help="Transcription language hint (e.g. en).",
    )
    transcribe.set_defaults(func=run_transcribe)


def run_transcribe(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    result = plugin.transcribe_command(
        args.file,
        title=args.title,
        area=args.area,
        language=args.language,
        vault=vault,
    )
    return result, 0


def render(result: dict) -> str:
    return capture_cmd.render(result)
