"""Turn a blind grading sheet into an .xlsx for a human grader, and back.

`export` writes one row per answer: the question, the answer, a link to the
cited code, the rubric criteria, and yellow Y/N cells to fill in. `import`
reads the grader's workbook (saved by Excel, Numbers, LibreOffice or Google
Sheets) and writes a filled copy of the JSONL sheet for
`evals.grade_answers summarize`. The original sheet is never modified.

The workbook is written and read with the standard library only (an .xlsx
is a zip of XML parts), so grading needs no extra dependency.

  python -m evals.grading_spreadsheet export SHEET.jsonl --output grading.xlsx
  python -m evals.grading_spreadsheet import SHEET.jsonl grading.xlsx \
      --output SHEET.filled.jsonl
"""

import argparse
import json
import math
import re
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from xml.etree import ElementTree
from xml.sax.saxutils import escape

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

GRADING_SHEET = "Grading"
CODE_SHEET = "Code links"
INSTRUCTIONS_WIDTH = 90
EXAMPLE_ID = "EXAMPLE"
MAX_CRITERIA = 5
FIRST_ANSWER_ROW = 3  # row 1 is the header, row 2 the worked example

# (header, width in characters); criteria cells are headed "1".."5".
COLUMNS = [
    ("ID", 9),
    ("Question", 42),
    ("Answer", 70),
    ("Code", 13),
    ("Criteria", 60),
    *((str(n), 5) for n in range(1, MAX_CRITERIA + 1)),
    ("Citations support", 11),
    ("Notes", 28),
    ("# criteria", 9),
    ("Status", 9),
]
HEADERS = [header for header, _ in COLUMNS]
SUPPORT, NOTES, COUNT, STATUS = (
    "Citations support",
    "Notes",
    "# criteria",
    "Status",
)
DONE = "done"

# Style ids in STYLES below.
HEADER, BODY, INPUT, NOT_APPLICABLE, LINK, ID_STYLE, TITLE, PLAIN, NOTE_INPUT = range(
    1, 10
)

YES = {"Y", "YES", "TRUE", "1", "是"}
NO = {"N", "NO", "FALSE", "0", "否"}
BLANK = {"", "—", "-"}


class GradingSpreadsheetError(ValueError):
    """The workbook can't be turned into a complete grading sheet."""


def column_letter(index: int) -> str:
    """1 -> A, 27 -> AA."""
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


COLUMN = {header: column_letter(i) for i, header in enumerate(HEADERS, start=1)}


def clean(text: str) -> str:
    """Escape for XML, dropping control characters XML 1.0 forbids."""
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text))


def text_cell(ref: str, value: str, style: int) -> str:
    return (
        f'<c r="{ref}" s="{style}" t="inlineStr">'
        f'<is><t xml:space="preserve">{clean(value)}</t></is></c>'
    )


def formula_cell(ref: str, formula: str, style: int, cached: str | int) -> str:
    """A formula plus its current value, for apps that show cached results.

    Excel recalculates on open (fullCalcOnLoad); previewers such as Quick
    Look only display the cached value.
    """
    if isinstance(cached, int):
        return f'<c r="{ref}" s="{style}"><f>{clean(formula)}</f><v>{cached}</v></c>'
    return (
        f'<c r="{ref}" s="{style}" t="str"><f>{clean(formula)}</f>'
        f"<v>{clean(cached)}</v></c>"
    )


def number_cell(ref: str, value: int, style: int) -> str:
    return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'


def display_width(text: str) -> int:
    """Approximate width in Latin characters; CJK characters count double."""
    return sum(2 if ord(character) >= 0x2E80 else 1 for character in text)


def row_height(cells: list[tuple[str, float]]) -> float:
    """Estimate wrapped height for (text, column width) pairs.

    Rows written without a height are not reliably autofit when the file
    is opened, so long answers would show as one clipped line.
    """
    lines = 1
    for text, width in cells:
        per_line = width * 1.15
        lines = max(
            lines,
            sum(
                max(1, math.ceil(display_width(part) / per_line))
                for part in text.split("\n")
            ),
        )
    return min(409.0, 13.0 * lines + 4)


def row_xml(number: int, cells: list[str], height: float | None = None) -> str:
    size = f' ht="{height:.1f}" customHeight="1"' if height else ""
    return f'<row r="{number}"{size}>{"".join(cells)}</row>'


def worksheet_xml(
    rows: list[str],
    widths: list[float],
    *,
    freeze: str | None = None,
    selected: bool = False,
    validation_ranges: list[str] = (),
    choices: tuple[str, ...] = ("Y", "N"),
    choices_help: str = "Enter Y (met) or N (not met).",
) -> str:
    tab = ' tabSelected="1"' if selected else ""
    view = f'<sheetView workbookViewId="0"{tab}'
    if freeze:
        # Freeze the rows above and the columns left of the `freeze` cell.
        column, row = re.fullmatch(r"([A-Z])(\d+)", freeze).groups()
        x_split, y_split = ord(column) - ord("A"), int(row) - 1
        pane = "bottomRight" if x_split else "bottomLeft"
        split = f'xSplit="{x_split}" ' if x_split else ""
        view += (
            f'><pane {split}ySplit="{y_split}" topLeftCell="{freeze}" '
            f'activePane="{pane}" state="frozen"/>'
            f'<selection pane="{pane}" activeCell="{freeze}" sqref="{freeze}"/>'
            "</sheetView>"
        )
    else:
        view += "/>"
    columns = "".join(
        f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>'
        for i, width in enumerate(widths, start=1)
    )
    validations = ""
    if validation_ranges:
        validations = (
            '<dataValidations count="1">'
            '<dataValidation type="list" allowBlank="1" showErrorMessage="1" '
            f'errorTitle="{escape(" or ".join(choices))}" '
            f'error="{escape(choices_help)}" '
            f'sqref="{" ".join(validation_ranges)}">'
            f'<formula1>"{escape(",".join(choices))}"</formula1>'
            "</dataValidation></dataValidations>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">'
        f"<sheetViews>{view}</sheetViews>"
        '<sheetFormatPr defaultRowHeight="15"/>'
        f"<cols>{columns}</cols>"
        f"<sheetData>{''.join(rows)}</sheetData>"
        f"{validations}"
        '<pageMargins left="0.5" right="0.5" top="0.75" bottom="0.75" '
        'header="0.3" footer="0.3"/>'
        "</worksheet>"
    )


STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{MAIN_NS}">
<fonts count="3">
<font><sz val="10"/><name val="Arial"/><family val="2"/></font>
<font><b/><sz val="10"/><name val="Arial"/><family val="2"/></font>
<font><u/><sz val="10"/><color rgb="FF0563C1"/><name val="Arial"/><family val="2"/></font>
</fonts>
<fills count="5">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFFF2CC"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFE7E6E6"/><bgColor indexed="64"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFDDEBF7"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="2">
<border><left/><right/><top/><bottom/><diagonal/></border>
<border><left style="thin"><color rgb="FFBFBFBF"/></left><right style="thin"><color rgb="FFBFBFBF"/></right><top style="thin"><color rgb="FFBFBFBF"/></top><bottom style="thin"><color rgb="FFBFBFBF"/></bottom><diagonal/></border>
</borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="10">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="2" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="top"/></xf>
<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="top"/></xf>
<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1"><alignment vertical="top"/></xf>
<xf numFmtId="0" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1"><alignment vertical="top"/></xf>
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="2" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


INSTRUCTIONS = [
    ("Blind grading sheet", TITLE),
    ("", PLAIN),
    (
        "1. Fill in only the yellow cells on the Grading sheet: columns 1–5 and "
        "Citations support. Choose Y (met) or N (not met) from the dropdown. "
        "Notes are optional.",
        PLAIN,
    ),
    (
        "2. A grey “—” means the question has fewer criteria; leave it as is.",
        PLAIN,
    ),
    (
        "3. For each row, read the Question and the Answer, then judge each "
        "numbered criterion in the Criteria column. If an answer only partly "
        "meets a criterion, mark N.",
        PLAIN,
    ),
    (
        "4. Citations support: click the Code cell to jump to the Code links "
        "sheet, open the GitHub links to read the cited source, and mark Y only "
        "if that code actually supports what the answer claims.",
        PLAIN,
    ),
    (
        "5. Judge against the criteria only. Do not try to guess how an answer "
        "was produced from its length or style.",
        PLAIN,
    ),
    (
        "6. Row 2 (EXAMPLE) shows how a finished row looks and is not graded. "
        "The Status column shows “done” once every cell in a row is filled.",
        PLAIN,
    ),
    (
        "7. Do not edit the ID column, delete rows, or change questions or "
        "answers. Save the finished workbook as .xlsx and send it back.",
        PLAIN,
    ),
    ("", PLAIN),
]

EXAMPLE = {
    "question": "Where does Session.request merge per-request settings "
    "with session defaults?",
    "answer": "Session.request builds a Request and calls prepare_request, "
    "which merges headers, params and auth with the session's values via "
    "merge_setting before sending.",
    "criteria": [
        "Names prepare_request as the place where request and session settings "
        "are merged.",
        "Explains that merge_setting lets per-request values override session "
        "defaults.",
    ],
    "met": [True, False],
    "support": True,
    "notes": "Criterion 2: says values are merged but not which side wins.",
}


def mark(value: bool) -> str:
    return "Y" if value else "N"


def grading_rows(
    sheet_rows: list[dict],
    code_rows: dict[str, int],
    grades: dict[str, tuple[list[bool], bool, str]] | None,
) -> tuple[list[str], list[str]]:
    rows = [
        row_xml(
            1,
            [text_cell(f"{COLUMN[h]}1", h, HEADER) for h in HEADERS],
            30,
        )
    ]
    validation = []

    def answer_row(number, grade_id, question, answer, criteria, citations, filled):
        criteria_text = "\n".join(f"{n}. {c}" for n, c in enumerate(criteria, 1))
        cells = [
            text_cell(f"A{number}", grade_id, ID_STYLE),
            text_cell(f"B{number}", question, BODY),
            text_cell(f"C{number}", answer, BODY),
        ]
        if citations is None:
            cells.append(text_cell(f"D{number}", "(example)", BODY))
        elif citations:
            cells.append(
                formula_cell(
                    f"D{number}",
                    f"HYPERLINK(\"#'{CODE_SHEET}'!A{code_rows[grade_id]}\","
                    f'"code ({citations})")',
                    LINK,
                    f"code ({citations})",
                )
            )
        else:
            cells.append(text_cell(f"D{number}", "(no citations)", BODY))
        cells.append(text_cell(f"E{number}", criteria_text, BODY))
        met, support, notes = filled or ([None] * len(criteria), None, "")
        for n in range(1, MAX_CRITERIA + 1):
            ref = f"{COLUMN[str(n)]}{number}"
            if n > len(criteria):
                cells.append(text_cell(ref, "—", NOT_APPLICABLE))
            elif met[n - 1] is None:
                cells.append(f'<c r="{ref}" s="{INPUT}"/>')
            else:
                cells.append(text_cell(ref, mark(met[n - 1]), INPUT))
        first, last = COLUMN["1"], COLUMN[str(len(criteria))]
        validation.append(f"{first}{number}:{last}{number}")
        support_ref = f"{COLUMN[SUPPORT]}{number}"
        validation.append(support_ref)
        cells.append(
            f'<c r="{support_ref}" s="{INPUT}"/>'
            if support is None
            else text_cell(support_ref, mark(support), INPUT)
        )
        cells.append(text_cell(f"{COLUMN[NOTES]}{number}", notes, NOTE_INPUT))
        cells.append(number_cell(f"{COLUMN[COUNT]}{number}", len(criteria), BODY))
        span = f"{COLUMN['1']}{number}:{COLUMN[SUPPORT]}{number}"
        cells.append(
            formula_cell(
                f"{COLUMN[STATUS]}{number}",
                f'IF(COUNTIF({span},"Y")+COUNTIF({span},"N")='
                f'{COLUMN[COUNT]}{number}+1,"{DONE}","")',
                BODY,
                DONE if None not in (*met, support) else "",
            )
        )
        widths = dict(COLUMNS)
        height = row_height(
            [
                (question, widths["Question"]),
                (answer, widths["Answer"]),
                (criteria_text, widths["Criteria"]),
                (notes, widths[NOTES]),
            ]
        )
        rows.append(row_xml(number, cells, height))

    answer_row(
        2,
        EXAMPLE_ID,
        EXAMPLE["question"],
        EXAMPLE["answer"],
        EXAMPLE["criteria"],
        None,
        (EXAMPLE["met"], EXAMPLE["support"], EXAMPLE["notes"]),
    )
    for number, row in enumerate(sheet_rows, start=FIRST_ANSWER_ROW):
        criteria = [item["criterion"] for item in row["checklist"]]
        answer_row(
            number,
            row["grade_id"],
            row["question"],
            row["answer"],
            criteria,
            len(row["citations"]),
            (grades or {}).get(row["grade_id"]),
        )
    return rows, validation


def code_link_rows(
    sheet_rows: list[dict], repository_url: str, commit: str
) -> tuple[list[str], dict[str, int]]:
    headers = ["ID", "#", "File", "Lines", "Open on GitHub", "Back to answer"]
    rows = [
        row_xml(
            1,
            [
                text_cell(f"{column_letter(i)}1", h, HEADER)
                for i, h in enumerate(headers, 1)
            ],
            20,
        )
    ]
    first_rows = {}
    number = 2
    for answer_number, row in enumerate(sheet_rows, start=FIRST_ANSWER_ROW):
        for n, citation in enumerate(row["citations"], start=1):
            first_rows.setdefault(row["grade_id"], number)
            start, end = citation["start_line"], citation["end_line"]
            url = (
                f"{repository_url}/blob/{commit}/{quote(citation['path'])}"
                f"#L{start}-L{end}"
            )
            rows.append(
                row_xml(
                    number,
                    [
                        text_cell(f"A{number}", row["grade_id"], ID_STYLE),
                        number_cell(f"B{number}", n, BODY),
                        text_cell(f"C{number}", citation["path"], BODY),
                        text_cell(f"D{number}", f"{start}-{end}", BODY),
                        formula_cell(
                            f"E{number}", f'HYPERLINK("{url}","open")', LINK, "open"
                        ),
                        formula_cell(
                            f"F{number}",
                            f"HYPERLINK(\"#'{GRADING_SHEET}'!A{answer_number}\","
                            '"back")',
                            LINK,
                            "back",
                        ),
                    ],
                )
            )
            number += 1
    return rows, first_rows


def instruction_rows(answer_count: int, done_count: int) -> list[str]:
    rows = [
        row_xml(
            n,
            [text_cell(f"A{n}", text, style)] if text else [],
            row_height([(text, INSTRUCTIONS_WIDTH)]) if text else None,
        )
        for n, (text, style) in enumerate(INSTRUCTIONS, start=1)
    ]
    n = len(INSTRUCTIONS) + 1
    last = FIRST_ANSWER_ROW + answer_count - 1
    status = f"'{GRADING_SHEET}'!{COLUMN[STATUS]}{FIRST_ANSWER_ROW}:"
    status += f"{COLUMN[STATUS]}{last}"
    ids = f"'{GRADING_SHEET}'!A{FIRST_ANSWER_ROW}:A{last}"
    rows.append(
        row_xml(
            n,
            [
                text_cell(f"A{n}", "Progress: answers done / total", TITLE),
                formula_cell(f"B{n}", f'COUNTIF({status},"{DONE}")', BODY, done_count),
                formula_cell(f"C{n}", f"COUNTA({ids})", BODY, answer_count),
            ],
        )
    )
    return rows


def write_workbook(
    sheet_rows: list[dict],
    output: Path,
    repository_url: str,
    commit: str,
    grades: dict[str, tuple[list[bool], bool, str]] | None = None,
) -> None:
    """`grades` pre-fills answers by grade_id; used by tests."""
    too_long = [
        row["grade_id"] for row in sheet_rows if len(row["checklist"]) > MAX_CRITERIA
    ]
    if too_long:
        raise GradingSpreadsheetError(
            f"More than {MAX_CRITERIA} criteria for {', '.join(too_long)}."
        )
    code_rows, first_code_rows = code_link_rows(sheet_rows, repository_url, commit)
    answer_rows, validation = grading_rows(sheet_rows, first_code_rows, grades)
    sheets = [
        (
            "Instructions",
            worksheet_xml(
                instruction_rows(
                    len(sheet_rows),
                    sum(
                        None not in (*met, support)
                        for met, support, _ in (grades or {}).values()
                    ),
                ),
                [INSTRUCTIONS_WIDTH, 10, 10],
                selected=True,
            ),
        ),
        (
            GRADING_SHEET,
            worksheet_xml(
                answer_rows,
                [width for _, width in COLUMNS],
                freeze="B2",
                validation_ranges=validation,
            ),
        ),
        (CODE_SHEET, worksheet_xml(code_rows, [9, 4, 36, 10, 14, 13], freeze="A2")),
    ]
    write_package(output, sheets)


def write_package(output: Path, sheets: list[tuple[str, str]]) -> None:
    """Zip (sheet name, worksheet XML) pairs into an .xlsx with STYLES."""
    sheet_type = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{sheet_type}.sheet.main+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            f'ContentType="{sheet_type}.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + f'<Override PartName="/xl/styles.xml" ContentType="{sheet_type}.styles+xml"/>'
        "</Types>"
    )
    package_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{PKG_REL_NS}">'
        f'<Relationship Id="rId1" Type="{REL_NS}/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">'
        '<bookViews><workbookView activeTab="0"/></bookViews><sheets>'
        + "".join(
            f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, (name, _) in enumerate(sheets, start=1)
        )
        + '</sheets><calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{PKG_REL_NS}">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="{REL_NS}/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{REL_NS}/styles" '
        'Target="styles.xml"/></Relationships>'
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", content_types)
        package.writestr("_rels/.rels", package_rels)
        package.writestr("xl/workbook.xml", workbook)
        package.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        package.writestr("xl/styles.xml", STYLES)
        for i, (_, xml) in enumerate(sheets, start=1):
            package.writestr(f"xl/worksheets/sheet{i}.xml", xml)


def read_sheet(path: Path, name: str) -> dict[int, dict[str, object]]:
    """Cell values of one sheet as {row: {column letter: value}}."""
    main = f"{{{MAIN_NS}}}"
    with zipfile.ZipFile(path) as package:
        workbook = ElementTree.fromstring(package.read("xl/workbook.xml"))
        sheet = next(
            (s for s in workbook.iter(f"{main}sheet") if s.get("name") == name), None
        )
        if sheet is None:
            raise GradingSpreadsheetError(f"The workbook has no {name!r} sheet.")
        rel_id = sheet.get(f"{{{REL_NS}}}id")
        rels = ElementTree.fromstring(package.read("xl/_rels/workbook.xml.rels"))
        target = next(
            r.get("Target")
            for r in rels.iter(f"{{{PKG_REL_NS}}}Relationship")
            if r.get("Id") == rel_id
        )
        part = (
            target.lstrip("/")
            if target.startswith("/")
            else str(PurePosixPath("xl") / target)
        )
        shared = []
        if "xl/sharedStrings.xml" in package.namelist():
            strings = ElementTree.fromstring(package.read("xl/sharedStrings.xml"))
            for item in strings.iter(f"{main}si"):
                # Skip phonetic runs (rPh); keep plain and rich-text runs.
                texts = [t.text or "" for t in item.findall(f"{main}t")]
                texts += [t.text or "" for t in item.findall(f"{main}r/{main}t")]
                shared.append("".join(texts))
        root = ElementTree.fromstring(package.read(part))

    cells: dict[int, dict[str, object]] = {}
    for cell in root.iter(f"{main}c"):
        column, row = re.fullmatch(r"([A-Z]+)(\d+)", cell.get("r")).groups()
        kind = cell.get("t")
        value_node = cell.find(f"{main}v")
        raw = value_node.text if value_node is not None else None
        if kind == "s" and raw is not None:
            value = shared[int(raw)]
        elif kind == "inlineStr":
            value = "".join(t.text or "" for t in cell.iter(f"{main}t"))
        elif kind == "b" and raw is not None:
            value = raw == "1"
        else:
            value = raw
        cells.setdefault(int(row), {})[column] = value
    return cells


def parse_mark(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    text = "" if value is None else str(value).strip()
    if text.endswith(".0"):  # numbers typed as 1 / 0 may come back as 1.0
        text = text[:-2]
    if text.upper() in YES or text in YES:
        return True
    if text.upper() in NO or text in NO:
        return False
    if text in BLANK:
        return None
    raise ValueError(text)


def import_grades(sheet_rows: list[dict], workbook: Path) -> list[dict]:
    """The JSONL rows with `met` and `citations_support_answer` filled in."""
    cells = read_sheet(workbook, GRADING_SHEET)
    header = {str(value).strip(): letter for letter, value in cells.get(1, {}).items()}
    missing_headers = [
        h for h in ["ID", *map(str, range(1, 6)), SUPPORT] if h not in header
    ]
    if missing_headers:
        raise GradingSpreadsheetError(
            f"Grading sheet is missing columns: {', '.join(missing_headers)}."
        )

    problems: list[str] = []
    by_id: dict[str, dict[str, object]] = {}
    for number, row in sorted(cells.items()):
        if number == 1:
            continue
        grade_id = str(row.get(header["ID"]) or "").strip()
        if not grade_id or grade_id == EXAMPLE_ID:
            continue
        if grade_id in by_id:
            problems.append(f"{grade_id}: appears in more than one row")
        by_id[grade_id] = row

    known = {row["grade_id"] for row in sheet_rows}
    problems += [
        f"{gid}: not in the grading sheet" for gid in by_id if gid not in known
    ]

    filled = []
    for row in sheet_rows:
        grade_id = row["grade_id"]
        values = by_id.get(grade_id)
        if values is None:
            problems.append(f"{grade_id}: row is missing from the workbook")
            continue
        result = json.loads(json.dumps(row))
        for n, item in enumerate(result["checklist"], start=1):
            try:
                item["met"] = parse_mark(values.get(header[str(n)]))
            except ValueError as error:
                problems.append(f"{grade_id}: criterion {n} is {error}, not Y or N")
                continue
            if item["met"] is None:
                problems.append(f"{grade_id}: criterion {n} is empty")
        try:
            result["citations_support_answer"] = parse_mark(values.get(header[SUPPORT]))
        except ValueError as error:
            problems.append(f"{grade_id}: citations support is {error}, not Y or N")
        else:
            if result["citations_support_answer"] is None:
                problems.append(f"{grade_id}: citations support is empty")
        notes = values.get(header[NOTES]) if NOTES in header else None
        if notes and str(notes).strip():
            result["notes"] = str(notes).strip()
        filled.append(result)

    if problems:
        shown = "\n  ".join(problems[:30])
        more = f"\n  ... and {len(problems) - 30} more" if len(problems) > 30 else ""
        raise GradingSpreadsheetError(
            f"{len(problems)} problem(s) in {workbook.name}:\n  {shown}{more}"
        )
    return filled


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def pinned_source(repository_id: str) -> tuple[str, str]:
    from app.services.repositories import pinned_repositories

    for repository in pinned_repositories():
        if repository.repository_id == repository_id:
            return repository.url.removesuffix(".git"), repository.commit
    raise GradingSpreadsheetError(f"{repository_id} is not a pinned repository.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export_parser = commands.add_parser("export", help="Write the grader's workbook")
    export_parser.add_argument("sheet", type=Path)
    export_parser.add_argument("--output", type=Path, required=True)
    export_parser.add_argument("--repository", default="requests")
    import_parser = commands.add_parser(
        "import", help="Read a filled workbook back into a JSONL sheet"
    )
    import_parser.add_argument("sheet", type=Path)
    import_parser.add_argument("workbook", type=Path)
    import_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    try:
        if args.command == "export":
            if args.output.exists():
                parser.error(f"{args.output} already exists; not overwriting it.")
            url, commit = pinned_source(args.repository)
            rows = load_jsonl(args.sheet)
            write_workbook(rows, args.output, url, commit)
            print(f"Wrote {len(rows)} answers to {args.output}")
        else:
            if args.output.resolve() == args.sheet.resolve():
                parser.error("--output must differ from the original sheet.")
            filled = import_grades(load_jsonl(args.sheet), args.workbook)
            args.output.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in filled),
                encoding="utf-8",
            )
            print(f"Wrote {len(filled)} graded answers to {args.output}")
    except GradingSpreadsheetError as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
