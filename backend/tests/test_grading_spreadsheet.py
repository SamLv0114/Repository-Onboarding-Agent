import json
import zipfile
from xml.etree import ElementTree

import pytest

from evals.grading_spreadsheet import (
    GRADING_SHEET,
    MAIN_NS,
    PKG_REL_NS,
    REL_NS,
    GradingSpreadsheetError,
    import_grades,
    read_sheet,
    write_workbook,
)

URL, COMMIT = "https://github.com/psf/requests", "b25c87d7cb8d"


def sheet_rows():
    return [
        {
            "grade_id": "A0001",
            "question": "Where is the redirect limit enforced?",
            "answer": "In resolve_redirects <see sessions.py> & friends.",
            "citations": [
                {"path": "src/requests/sessions.py", "start_line": 10, "end_line": 20}
            ],
            "checklist": [
                {"criterion": "Names resolve_redirects.", "met": None},
                {"criterion": "Mentions TooManyRedirects.", "met": None},
            ],
            "citations_support_answer": None,
        },
        {
            "grade_id": "A0002",
            "question": "What does CaseInsensitiveDict do?",
            "answer": "Lower-cases keys.\nKeeps original casing.",
            "citations": [],
            "checklist": [
                {"criterion": "One.", "met": None},
                {"criterion": "Two.", "met": None},
                {"criterion": "Three.", "met": None},
            ],
            "citations_support_answer": None,
        },
    ]


def test_round_trip_fills_only_the_grades(tmp_path):
    rows = sheet_rows()
    workbook = tmp_path / "grading.xlsx"
    write_workbook(
        rows,
        workbook,
        URL,
        COMMIT,
        grades={
            "A0001": ([True, False], True, "second half missing"),
            "A0002": ([False, True, True], False, ""),
        },
    )

    filled = import_grades(rows, workbook)

    assert [[c["met"] for c in r["checklist"]] for r in filled] == [
        [True, False],
        [False, True, True],
    ]
    assert [r["citations_support_answer"] for r in filled] == [True, False]
    assert filled[0]["notes"] == "second half missing"
    assert "notes" not in filled[1]
    # Everything grade_answers compares must be untouched.
    for original, graded in zip(rows, filled):
        for field in ("grade_id", "question", "answer", "citations"):
            assert graded[field] == original[field]
        assert [c["criterion"] for c in graded["checklist"]] == [
            c["criterion"] for c in original["checklist"]
        ]
    assert rows[0]["checklist"][0]["met"] is None  # input not mutated


def test_workbook_is_well_formed_with_links_and_dropdowns(tmp_path):
    workbook = tmp_path / "grading.xlsx"
    write_workbook(sheet_rows(), workbook, URL, COMMIT)

    with zipfile.ZipFile(workbook) as package:
        for name in package.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(package.read(name))
        grading = package.read("xl/worksheets/sheet2.xml").decode()
        code = package.read("xl/worksheets/sheet3.xml").decode()

    assert '<formula1>"Y,N"</formula1>' in grading
    assert "F3:G3" in grading and "F4:H4" in grading  # only real criteria
    assert "&lt;see sessions.py&gt; &amp; friends" in grading
    assert f"{URL}/blob/{COMMIT}/src/requests/sessions.py#L10-L20" in code
    cells = read_sheet(workbook, GRADING_SHEET)
    assert cells[2]["A"] == "EXAMPLE"
    assert cells[4]["J"] == "—"  # a fifth criterion doesn't exist


def test_incomplete_or_invalid_grades_are_reported(tmp_path):
    rows = sheet_rows()
    workbook = tmp_path / "grading.xlsx"
    write_workbook(
        rows, workbook, URL, COMMIT, grades={"A0001": ([True, None], None, "")}
    )

    with pytest.raises(GradingSpreadsheetError) as error:
        import_grades(rows, workbook)

    message = str(error.value)
    assert "A0001: criterion 2 is empty" in message
    assert "A0001: citations support is empty" in message
    assert "A0002: criterion 1 is empty" in message


def excel_style_workbook(path, rows):
    """A workbook the way Excel saves it: shared strings and boolean cells."""
    strings = []

    def shared(text):
        strings.append(text)
        return len(strings) - 1

    sheet_rows_xml = []
    for number, cells in rows.items():
        xml = []
        for ref, value in cells.items():
            if isinstance(value, bool):
                xml.append(f'<c r="{ref}{number}" t="b"><v>{int(value)}</v></c>')
            else:
                xml.append(f'<c r="{ref}{number}" t="s"><v>{shared(value)}</v></c>')
        sheet_rows_xml.append(f'<row r="{number}">{"".join(xml)}</row>')
    shared_xml = "".join(
        # One plain string and one rich-text run, as Excel writes them.
        f"<si><r><t>{text}</t></r></si>" if i % 2 else f"<si><t>{text}</t></si>"
        for i, text in enumerate(strings)
    )
    with zipfile.ZipFile(path, "w") as package:
        package.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}"><sheets>'
            f'<sheet name="Instructions" sheetId="1" r:id="rId1"/>'
            f'<sheet name="{GRADING_SHEET}" sheetId="2" r:id="rId2"/>'
            "</sheets></workbook>",
        )
        package.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{PKG_REL_NS}">'
            f'<Relationship Id="rId1" Type="{REL_NS}/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{REL_NS}/worksheet" '
            'Target="/xl/worksheets/sheet7.xml"/></Relationships>',
        )
        package.writestr(
            "xl/sharedStrings.xml", f'<sst xmlns="{MAIN_NS}">{shared_xml}</sst>'
        )
        package.writestr(
            "xl/worksheets/sheet7.xml",
            f'<worksheet xmlns="{MAIN_NS}"><sheetData>{"".join(sheet_rows_xml)}'
            "</sheetData></worksheet>",
        )


def test_reads_workbooks_saved_by_spreadsheet_apps(tmp_path):
    workbook = tmp_path / "saved.xlsx"
    header = {"A": "ID", "F": "1", "G": "2", "H": "3", "I": "4", "J": "5"}
    header |= {"K": "Citations support", "L": "Notes"}
    excel_style_workbook(
        workbook,
        {
            1: header,
            2: {"A": "EXAMPLE", "F": "Y"},
            # Rows may come back in any order after sorting.
            4: {"A": "A0002", "F": "n", "G": True, "H": "Y", "K": "N"},
            3: {"A": "A0001", "F": "y", "G": "N", "K": "Y", "L": "ok"},
        },
    )

    filled = import_grades(sheet_rows(), workbook)

    assert [[c["met"] for c in r["checklist"]] for r in filled] == [
        [True, False],
        [False, True, True],
    ]
    assert [r["citations_support_answer"] for r in filled] == [True, False]
    assert json.loads(json.dumps(filled))[0]["notes"] == "ok"


def test_unknown_and_missing_rows_are_reported(tmp_path):
    workbook = tmp_path / "saved.xlsx"
    excel_style_workbook(
        workbook,
        {
            1: {
                "A": "ID",
                "F": "1",
                "G": "2",
                "H": "3",
                "I": "4",
                "J": "5",
                "K": "Citations support",
            },
            2: {"A": "A0001", "F": "Y", "G": "maybe", "K": "Y"},
            3: {"A": "A9999", "F": "Y", "K": "Y"},
        },
    )

    with pytest.raises(GradingSpreadsheetError) as error:
        import_grades(sheet_rows(), workbook)

    message = str(error.value)
    assert "A0001: criterion 2 is maybe, not Y or N" in message
    assert "A9999: not in the grading sheet" in message
    assert "A0002: row is missing from the workbook" in message
