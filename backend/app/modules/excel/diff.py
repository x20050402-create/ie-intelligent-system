from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.utils import get_column_letter

from app.modules.excel.parser import OPERATION_FIELDS, Operation


FIELD_COLUMNS = {field: get_column_letter(column + 1) for column, field in OPERATION_FIELDS.items()}
TRACKED_FIELDS = tuple(field for field in FIELD_COLUMNS if field not in {"op_no", "std_time", "score"})


@dataclass(frozen=True)
class Change:
    row_index: int
    op_no: str | None
    part_name: str | None
    work_type: str | None
    op_name: str | None
    field_name: str
    change_type: str
    old_value: str | None
    new_value: str | None
    is_confirmed: bool


def _display(value: str | Decimal | None) -> str | None:
    if isinstance(value, Decimal):
        text = str(value)
        if "E" in text:
            return text
        return text.rstrip("0").rstrip(".") if "." in text else text
    return value


def _field(row: Operation, field: str) -> str | None:
    return row.formulas.get(field) or _display(row.values.get(field))


def _business_value(row: Operation, field: str) -> str | None:
    return _display(row.values.get(field)) or row.formulas.get(field)


def _change(
    row: Operation, field: str, kind: str, old: str | None, new: str | None,
) -> Change:
    return Change(
        row.row_index, operation_number(row), _business_value(row, "part_name"), _business_value(row, "work_type"),
        _business_value(row, "op_name"), field, kind, old, new, kind not in {"MANUAL_CHECK", "SUSPECT_OP_NO_CHANGE"},
    )


def row_change(row: Operation, kind: str, *, added: bool) -> Change:
    name = _business_value(row, "op_name")
    return _change(row, "operation", kind, None if added else name, name if added else None)


def _same_field(old: Operation, new: Operation, field: str) -> bool:
    old_formula = old.formulas.get(field)
    new_formula = new.formulas.get(field)
    if old_formula is None or new_formula is None:
        return old_formula == new_formula and old.values.get(field) == new.values.get(field)
    if old_formula == new_formula:
        return True

    # Shared formulas have already been expanded by openpyxl. Compare
    # relative references at the same cell when a matched operation moved.
    if old.row_index == new.row_index:
        return False
    column = FIELD_COLUMNS[field]
    try:
        translated = Translator(old_formula, origin=f"{column}{old.row_index}").translate_formula(
            f"{column}{new.row_index}"
        )
    except (TokenizerError, TranslatorError):
        return False
    return translated == new_formula


def _compare_fields(old: Operation, new: Operation) -> list[Change]:
    return [
        _change(new, field, "MODIFY", _field(old, field), _field(new, field))
        for field in TRACKED_FIELDS if not _same_field(old, new, field)
    ]


def operation_number(row: Operation) -> str | None:
    return _display(row.values.get("op_no"))


def _unique_numbers(rows: tuple[Operation, ...]) -> dict[str, Operation]:
    counts = Counter(operation_number(row) for row in rows)
    return {number: row for row in rows if (number := operation_number(row)) and counts[number] == 1}


def _normalized(row: Operation, field: str) -> str:
    return " ".join((_display(row.values.get(field)) or "").lower().split())


def _group(rows: list[Operation]) -> dict[tuple[str, str], list[tuple[Operation, str]]]:
    groups = defaultdict(list)
    for row in rows:
        name = _normalized(row, "op_name")
        if name:
            key = (_normalized(row, "part_name"), _normalized(row, "work_type"))
            groups[key].append((row, name))
    return groups


def _suspect_pairs(old: list[Operation], new: list[Operation]) -> list[tuple[int, int]]:
    candidates = []
    new_groups = _group(new)
    for key, old_group in _group(old).items():
        for new_row, new_name in new_groups.get(key, ()):
            matcher = SequenceMatcher(None, "", new_name)
            for old_row, old_name in old_group:
                matcher.set_seq1(old_name)
                if matcher.quick_ratio() < 0.75:
                    continue
                similarity = matcher.ratio()
                if similarity >= 0.75:
                    candidates.append((
                        -similarity, abs(old_row.row_index - new_row.row_index),
                        old_row.row_index, new_row.row_index,
                    ))
    return [(old_row, new_row) for _, _, old_row, new_row in sorted(candidates)]


def compare_operations(old: tuple[Operation, ...], new: tuple[Operation, ...]) -> list[Change]:
    old_left = {row.row_index: row for row in old}
    new_left = {row.row_index: row for row in new}
    old_unique, new_unique = _unique_numbers(old), _unique_numbers(new)
    old_unique_rows = {row.row_index for row in old_unique.values()}
    new_unique_rows = {row.row_index for row in new_unique.values()}
    shared_numbers = sorted(old_unique.keys() & new_unique.keys())
    changes = []

    # Step 1. Resolve same-number slot transitions before matching formal rows.
    for number in shared_numbers:
        before, after = old_unique[number], new_unique[number]
        if before.is_spare == after.is_spare:
            continue
        del old_left[before.row_index], new_left[after.row_index]
        changes.append(row_change(after, "ADD", added=True) if before.is_spare
                       else row_change(before, "DELETE", added=False))

    # Step 2. Resolve the remaining exact matches and positional exceptions.
    for number in shared_numbers:
        before, after = old_unique[number], new_unique[number]
        if before.row_index not in old_left:
            continue
        del old_left[before.row_index], new_left[after.row_index]
        if not before.is_spare:
            changes.extend(_compare_fields(before, after))

    for index in sorted(old_left.keys() & new_left.keys()):
        before, after = old_left[index], new_left[index]
        if before.is_spare or after.is_spare or (index in old_unique_rows and index in new_unique_rows):
            continue
        changes.extend(_compare_fields(before, after))
        del old_left[index], new_left[index]

    # Step 3. Only unmatched formal rows with unique nonempty numbers can be
    # associated by similarity. Consume candidates in the prescribed order.
    old_formal = [row for row in old_left.values() if not row.is_spare and row.row_index in old_unique_rows]
    new_formal = [row for row in new_left.values() if not row.is_spare and row.row_index in new_unique_rows]
    for old_index, new_index in _suspect_pairs(old_formal, new_formal):
        if old_index not in old_left or new_index not in new_left:
            continue
        before, after = old_left.pop(old_index), new_left.pop(new_index)
        changes.append(_change(
            after, "op_no", "SUSPECT_OP_NO_CHANGE", operation_number(before), operation_number(after),
        ))
        changes.extend(_compare_fields(before, after))

    for remaining, unique, kind, added in (
        (old_left, old_unique_rows, "DELETE", False), (new_left, new_unique_rows, "ADD", True),
    ):
        for index, row in remaining.items():
            if not row.is_spare:
                changes.append(row_change(row, kind if index in unique else "MANUAL_CHECK", added=added))
    return sorted(changes, key=lambda item: (item.row_index, item.change_type, item.field_name))
