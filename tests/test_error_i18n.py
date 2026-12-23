"""Localized error catalogs (``translations/errors.<lang>.json``) + provenance gate.

i18n-shipping.md §5 / wave 2. stapel-notifications rolls out the same
``stapel_core.i18n`` catalog contour stapel-auth piloted (wave 1, commit
c55a347) to the ``errors`` domain here: the en canon lives in ``errors.py``
(``register_service_errors``) plus the cross-cutting core/verification/captcha
keys, each target language ships as a flat
``translations/errors.<lang>.json`` catalog with a shared
``translations/.state.json`` provenance sidecar, and
:func:`check_translation_catalogs` gates coverage, staleness, params and
byte-stability.

Provenance of the localized values (honest, per §5):

* the bulk is **seeded** from the already-curated ``stapel-translate`` builtin
  fixtures (``origin: seed:stapel-builtin``) — requirement 5 ("clients don't
  spend tokens") met by copying the paid-for corpus, not re-running an LLM;
* the handful of keys the fixtures do not cover are **machine translations**
  recorded here per language in :data:`_MACHINE` and written with
  ``origin: llm`` (unreviewed — the gate's W-counter). In a live deployment
  ``translate_catalogs --domain errors --lang <lang> --llm`` produces these
  through the ``STAPEL_I18N["TRANSLATOR"]`` comm seam; offline they come from
  that map so the module regenerates deterministically without a live LLM.

Adding a language is a three-line change here: append the tag to
:data:`LANGUAGES`, add its ``_MACHINE_<TAG>`` table for whatever the corpus
misses, and regenerate. Everything else — the catalog, the provenance sidecar,
the reference doc, the gate — follows.

Regenerate after adding/changing an error key or a translation:

    STAPEL_REGEN_ERROR_I18N=1 python -m pytest tests/test_error_i18n.py::test_regen

then commit ``translations/errors.<lang>.json`` + ``translations/.state.json``
+ ``docs/errors.<lang>.md``. Without the env var the same module is the CI gate.
"""
import io
import os
from pathlib import Path

from django.core.management import call_command

from stapel_core.i18n import (
    check_translation_catalogs,
    source_texts,
    summarize,
    translate_catalog,
)
from stapel_core.i18n.catalogs import load_catalog_file

from stapel_notifications._codegen import scoped_error_registry

REPO = Path(__file__).resolve().parent.parent
TRANSLATIONS = REPO / "translations"
DOCS = REPO / "docs"
#: Languages this module ships error catalogs in. en is the canon (the
#: registry literals); every other tag needs a catalog + a docs page.
LANGUAGES = ["en", "ru", "es"]
#: The languages that need a catalog — everything but the source language.
TARGET_LANGUAGES = [lang for lang in LANGUAGES if lang != "en"]

#: stapel-translate builtin fixtures (the curated seed corpus). Overridable for
#: an out-of-tree checkout via STAPEL_TRANSLATE_FIXTURES.
_FIXTURES = Path(
    os.environ.get(
        "STAPEL_TRANSLATE_FIXTURES",
        REPO.parent / "stapel-translate" / "fixtures" / "builtin",
    )
)

#: Machine translations (origin: llm) of the error keys the builtin fixtures do
#: not cover. Add a key here only when this module OWNS it and the curated
#: corpus misses it — the two entries that used to live here
#: (verification/network) are core-owned, so this module neither translates nor
#: ships them. All param-free; edit here + regen when the en changes.
_MACHINE_RU: dict[str, str] = {
    "error.404.device_not_found": "Устройство не найдено или зарегистрировано не на вас.",
    "error.400.read_target_required": "Укажите ровно одно: непустой список «ids» или «all»: true.",
    "error.400.invalid_device_id": "device_id должен быть непрозрачным случайным значением длиной от 16 до 255 символов (буквы, цифры и - . _ ~ : + / =), созданным один раз на установку.",
    "error.400.device_target_required": "Укажите ровно одно: «token» или «device_id».",
    "error.400.unknown_notification_category": "Неизвестная категория уведомлений: {category}.",
    "error.400.notification_category_mandatory": "Уведомления категории {category} нельзя отключить.",
    "error.400.unknown_category_channel": "Категория {category} не доставляется по каналу {channel}.",
    "error.400.invalid_quiet_hours": "Для тихих часов нужны время начала и окончания в формате ЧЧ:ММ.",
    "error.400.invalid_quiet_hours_mode": "Для {type} нельзя выбрать такой режим тихих часов.",
    "error.400.invalid_timezone": "Неизвестный часовой пояс: {timezone}.",
    "error.400.invalid_locale": "Не является языковым тегом BCP 47: {locale}.",
}

_MACHINE_ES: dict[str, str] = {
    "error.404.device_not_found": "Dispositivo no encontrado o no está registrado a tu nombre.",
    "error.400.read_target_required": "Envía exactamente uno: una lista «ids» no vacía, o «all»: true.",
    "error.400.invalid_device_id": "device_id debe ser un valor aleatorio opaco de 16 a 255 caracteres (letras, dígitos y - . _ ~ : + / =), generado una vez por instalación.",
    "error.400.device_target_required": "Envía exactamente uno: «token» o «device_id».",
    "error.400.unknown_notification_category": "Categoría de notificaciones desconocida: {category}.",
    "error.400.notification_category_mandatory": "Las notificaciones de la categoría {category} no se pueden desactivar.",
    "error.400.unknown_category_channel": "La categoría {category} no se envía por el canal {channel}.",
    "error.400.invalid_quiet_hours": "Las horas de silencio necesitan una hora de inicio y de fin en formato HH:MM.",
    "error.400.invalid_quiet_hours_mode": "Esa opción de horas de silencio no está disponible para {type}.",
    "error.400.invalid_timezone": "Zona horaria desconocida: {timezone}.",
    "error.400.invalid_locale": "No es una etiqueta de idioma BCP 47: {locale}.",
}

#: language -> machine-translation table, consulted for the keys the
#: curated corpus does not carry. Values land as ``origin: llm``.
_MACHINE = {"ru": _MACHINE_RU, "es": _MACHINE_ES}


class _DictTranslator:
    """Offline translator seam — returns fixed machine translations by key."""

    def __init__(self, table):
        self._table = table

    def translate(self, entries, source_language, target_language):
        return {k: self._table[k] for k in entries if k in self._table}


def _seed_from_fixtures(lang: str) -> dict[str, str]:
    """Flat ``{error.*: text}`` seed from the builtin fixtures for *lang*."""
    import json

    path = _FIXTURES / f"{lang}.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        k: v for k, v in data.items()
        if isinstance(k, str) and k.startswith("error.")
        and isinstance(v, str) and v
    }


def _regen(lang: str):
    """Materialize one target-language catalog from corpus + machine map."""
    return translate_catalog(
        "errors", lang, TRANSLATIONS,
        source_texts=source_texts("errors"),
        seed=_seed_from_fixtures(lang),
        seed_label="stapel-builtin",
        llm=True,
        translator=_DictTranslator(_MACHINE.get(lang, {})),
    )


def test_regen():
    """Regenerate (env-gated) or assert every catalog is a no-op regen (drift)."""
    if os.environ.get("STAPEL_REGEN_ERROR_I18N"):
        for lang in TARGET_LANGUAGES:
            result = _regen(lang)
            assert not result.missing, f"{lang}: still missing: {result.missing}"
        # Scoped like errors.json: the reference documents THIS library's
        # keys, not whichever siblings the emitting machine has installed.
        with scoped_error_registry():
            for lang in LANGUAGES:
                call_command("generate_error_docs", "--lang", lang,
                             "--out", str(DOCS), "--translations", str(TRANSLATIONS),
                             stdout=io.StringIO())
        return

    # Drift gate: regenerating in place (kept, since committed hashes match) must
    # not change any committed catalog.
    for lang in TARGET_LANGUAGES:
        path = TRANSLATIONS / f"errors.{lang}.json"
        before = path.read_bytes()
        _regen(lang)
        assert path.read_bytes() == before, (
            f"errors.{lang}.json drifted — run "
            f"STAPEL_REGEN_ERROR_I18N=1 pytest tests/test_error_i18n.py::test_regen"
        )


def test_catalog_gate_green():
    """E: missing / stale / params-mismatch / not-byte-stable — all zero."""
    issues = check_translation_catalogs(
        "errors", TRANSLATIONS,
        source_texts=source_texts("errors"),
        languages=LANGUAGES,
    )
    errors, _warnings = summarize(issues)
    blocking = [i for i in issues if i.level == "error"]
    assert not blocking, "\n".join(f"[{i.code}] {i.message}" for i in blocking)
    assert errors == 0


def test_every_language_covers_every_key_this_module_owns():
    """Coverage is scoped to OWNERSHIP (stapel-core 0.22.0).

    Core ships its own catalogs now and the loader merges the owner's, so a
    module that also translated core's keys was maintaining a second, drifting
    copy of them — the gate calls that ``foreign`` and fails on it. What this
    module still answers for is every key it owns, in every target language.
    """
    from stapel_core.i18n import owned_keys, owner_of_dir, source_owners

    source = owned_keys(
        source_texts("errors"),
        source_owners("errors"),
        owner_of_dir(TRANSLATIONS),
    )
    for lang in TARGET_LANGUAGES:
        catalog = load_catalog_file(TRANSLATIONS / f"errors.{lang}.json")
        missing = [k for k in source if k not in catalog]
        assert not missing, (
            f"{lang} catalog missing {len(missing)} key(s): {missing[:8]}"
        )


def test_translations_preserve_placeholders():
    """Every localized text keeps exactly the canon's ``{param}`` slots (§3)."""
    from stapel_core.i18n.domains import params_of

    source = source_texts("errors")
    for lang in TARGET_LANGUAGES:
        catalog = load_catalog_file(TRANSLATIONS / f"errors.{lang}.json")
        for key, text in catalog.items():
            if key in source:
                assert set(params_of(text)) == set(params_of(source[key])), \
                    f"{lang}: {key}"


def test_error_reference_matches_a_fresh_regeneration(tmp_path):
    """The committed reference is what the generator produces TODAY.

    ``test_error_docs_exist_for_every_language`` reads the committed file, so a
    reference that had stopped being reproducible stayed green: dropping the
    core-owned duplicates blanked those rows to ``_(en)_`` on the next
    regeneration, and nothing said so until somebody regenerated. stapel-core
    0.23.1 taught the reader to resolve a key this module does not own from its
    owner's catalog; this compares the bytes instead of trusting the file.
    """
    for lang in LANGUAGES:
        with scoped_error_registry():
            call_command("generate_error_docs", "--lang", lang, "--out", str(tmp_path),
                         "--translations", str(TRANSLATIONS), stdout=io.StringIO())
        assert (tmp_path / f"errors.{lang}.md").read_bytes() == \
            (DOCS / f"errors.{lang}.md").read_bytes(), (
                f"docs/errors.{lang}.md is stale — run "
                f"STAPEL_REGEN_ERROR_I18N=1 pytest tests/test_error_i18n.py::test_regen"
            )


def test_error_docs_exist_for_every_language():
    for lang in LANGUAGES:
        path = DOCS / f"errors.{lang}.md"
        assert path.is_file(), f"missing {path}"
    for lang in TARGET_LANGUAGES:
        assert "_(en)_" not in (DOCS / f"errors.{lang}.md").read_text(), (
            f"{lang} error reference has en-fallback rows — "
            f"the {lang} catalog is incomplete"
        )
