"""Check filter, calculation and HAVING expressions for Datasphere graphical views.

This is a small tokenizer, not a SQL parser. Anything it does not recognize is reported, never passed.
Function list: SAP Datasphere "SQL Functions Reference" (see docs/research.md, section 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

SCALAR_FUNCTIONS = frozenset(
    ["SUBARRAY", "TRIM_ARRAY", "CAST", "TO_BIGINT", "TO_BINARY", "TO_BLOB", "TO_BOOLEAN", "TO_CLOB", "TO_DATE", "TO_DATS", "TO_DECIMAL", "TO_DOUBLE", "TO_FIXEDCHAR", "TO_INT", "TO_INTEGER", "TO_NCLOB", "TO_NVARCHAR", "TO_REAL", "TO_SECONDDATE", "TO_SMALLDECIMAL", "TO_SMALLINT", "TO_TIME", "TO_TIMESTAMP", "TO_TINYINT", "TO_VARBINARY", "TO_VARCHAR", "ADD_DAYS", "ADD_MONTHS", "ADD_MONTHS_LAST", "ADD_NANO100", "ADD_SECONDS", "ADD_WORKDAYS", "ADD_YEARS", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "DAYNAME", "DAYOFMONTH", "DAYOFYEAR", "DAYS_BETWEEN", "HOUR", "ISOWEEK", "LAST_DAY", "LOCALTOUTC", "MINUTE", "MONTH", "MONTHNAME", "MONTHS_BETWEEN", "NEXT_DAY", "NOW", "QUARTER", "SECOND", "SECONDS_BETWEEN", "UTCTOLOCAL", "WEEK", "WEEKDAY", "WORKDAYS_BETWEEN", "YEAR", "YEARS_BETWEEN", "SCORE", "COALESCE", "CONVERT_CURRENCY", "CONVERT_UNIT", "GREATEST", "HASH_SHA256", "IFNULL", "LEAST", "SESSION_CONTEXT", "SESSION_USER", "SYSUUID", "WIDTH_BUCKET", "XMLEXTRACT", "XMLEXTRACTVALUE", "ABS", "ACOS", "ASIN", "ATAN", "ATAN2", "BITAND", "BITCOUNT", "BITNOT", "BITOR", "BITXOR", "CEIL", "COS", "COSH", "COT", "EXP", "FLOOR", "LN", "LOG", "MOD", "NDIV0", "POWER", "RAND", "ROUND", "SIGN", "SIN", "SINH", "SQRT", "TAN", "TANH", "UMINUS", "ESCAPE_DOUBLE_QUOTES", "ESCAPE_SINGLE_QUOTES", "IS_SQL_INJECTION_SAFE", "ABAP_ALPHANUM", "ABAP_LOWER", "ABAP_NUMC", "ABAP_UPPER", "ASCII", "BINTOHEX", "BINTOSTR", "CHAR", "CONCAT", "HEXTOBIN", "LCASE", "LEFT", "LENGTH", "LOCATE", "LOWER", "LPAD", "LTRIM", "NCHAR", "REPLACE", "RIGHT", "RPAD", "RTRIM", "SOUNDEX", "STRTOBIN", "SUBSTR_AFTER", "SUBSTR_BEFORE", "SUBSTRING", "UCASE", "UNICODE", "UPPER"]
)
SQL_VIEW_ONLY = frozenset({"REPLACE_REGEXPR", "SUBSTRING_REGEXPR"})
AGGREGATES = frozenset({"SUM", "COUNT", "MIN", "MAX"})
WINDOW_FUNCTIONS = frozenset(
    ["AVG", "BINNING", "CORR", "CORR_SPEARMAN", "COUNT", "CUBIC_SPLINE_APPROX", "CUME_DIST", "DENSE_RANK", "FIRST_VALUE", "LAG", "LAST_VALUE", "LEAD", "MAX", "MEDIAN", "MIN", "NTH_VALUE", "NTILE", "PERCENT_RANK", "RANDOM_PARTITION", "RANK", "ROW_NUMBER", "SERIES_FILTER", "STDDEV", "SUM", "VAR", "WEIGHTED_AVG"]
)
KEYWORDS = frozenset(["AND", "OR", "NOT", "IN", "LIKE", "IS", "NULL", "BETWEEN", "CASE", "WHEN", "THEN", "ELSE", "END", "TRUE", "FALSE", "ESCAPE"])
NO_PARENTHESES = frozenset({"CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "SESSION_USER", "SYSUUID"})
TYPES = frozenset(
    ["DATE", "TIME", "SECONDDATE", "TIMESTAMP", "TINYINT", "SMALLINT", "INTEGER", "INT", "BIGINT", "SMALLDECIMAL", "DECIMAL", "REAL", "DOUBLE", "BOOLEAN", "VARCHAR", "NVARCHAR", "CHAR", "NCHAR", "BINARY", "VARBINARY"]
)
QUERY_WORDS = frozenset(["SELECT", "WITH", "FROM", "WHERE", "JOIN", "UNION", "INTERSECT", "EXCEPT", "EXISTS", "GROUP", "HAVING", "LIMIT", "TOP"])
SCRIPT_WORDS = frozenset(["BEGIN", "DECLARE", "CALL", "INSERT", "UPDATE", "DELETE", "UPSERT", "MERGE", "RETURN", "IF", "FOR", "WHILE", "DO"])
WINDOW_WORDS = frozenset(["OVER", "PARTITION", "BY", "ORDER", "ASC", "DESC", "ROWS", "RANGE", "UNBOUNDED", "PRECEDING", "FOLLOWING", "CURRENT", "ROW", "NULLS", "FIRST", "LAST"])

_TOKEN = re.compile(
    r"\s+|(?P<comment>--|/\*)|(?P<string>'(?:[^']|'')*')|(?P<quoted>\"(?:[^\"]|\"\")+\")|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<param>:[A-Za-z_]\w*)|(?P<word>[A-Za-z_]\w*)|(?P<op>\|\||\*\*|<=|>=|!=|<>|=>|[-+*/%(),<>=.])"
)


@dataclass
class Problem:
    code: Literal["window_function", "subquery", "sqlscript", "function", "aggregate", "syntax"]
    text: str


@dataclass
class Expression:
    columns: list[str] = field(default_factory=list)
    parameters: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    has_window: bool = False


def _tokens(text: str) -> tuple[list[tuple[str, str]], str | None]:
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match:
            return out, f"Unexpected character {text[pos]!r}."
        if match.lastgroup:
            out.append((match.lastgroup, match[0]))
        pos = match.end()
    return out, None


def analyze(text: str, context: Literal["filter", "calculated", "having"], allow_window: bool = False) -> Expression:
    out = Expression()
    tokens, error = _tokens(text)
    if error:
        out.problems.append(Problem("syntax", error))
    if not tokens:
        out.problems.append(Problem("syntax", "The expression is empty."))

    words = {v.upper() for k, v in tokens if k == "word"}
    out.has_window = "OVER" in words
    window_ok = out.has_window and allow_window and context == "calculated"
    problems: dict[tuple[str, str], Problem] = {}

    def problem(code: str, message: str) -> None:
        problems.setdefault((code, message), Problem(code, message))  # type: ignore[arg-type]

    depth = 0
    in_cast: list[int] = []
    for i, (kind, value) in enumerate(tokens):
        following = tokens[i + 1][1] if i + 1 < len(tokens) else ""
        previous = tokens[i - 1][1].upper() if i else ""
        upper = value.upper()
        if kind == "comment":
            problem("syntax", "Comments are not allowed.")
        elif kind == "op":
            if value == "(":
                depth += 1
                if previous == "CAST":
                    in_cast.append(depth)
            elif value == ")":
                if in_cast and in_cast[-1] == depth:
                    in_cast.pop()
                depth -= 1
                if depth < 0:
                    problem("syntax", "Unbalanced parentheses.")
            elif value == ".":
                problem("syntax", "Use column names of the input node only, without a table prefix.")
        elif kind == "param":
            out.parameters.append(value[1:])
        elif kind == "quoted":
            if following != "=>":  # named function argument
                out.columns.append(value[1:-1].replace('""', '"'))
        elif kind == "word":
            if upper in QUERY_WORDS:
                problem("subquery", f"'{upper}' belongs to a subquery or CTE, which a graphical view node cannot hold.")
            elif upper in SCRIPT_WORDS and following != "(":
                problem("sqlscript", f"'{upper}' is SQLScript, which a graphical view cannot hold.")
            elif out.has_window and upper in WINDOW_WORDS:
                if not window_ok:
                    problem("window_function", "The expression uses a window function (OVER).")
            elif in_cast and previous == "AS" and upper in TYPES or in_cast and upper == "AS":
                pass
            elif following == "(" and upper not in KEYWORDS:
                _function(upper, context, window_ok, problem)
            elif upper in KEYWORDS or upper in NO_PARENTHESES or following == "=>":
                pass
            else:
                out.columns.append(value)
    if depth > 0:
        problem("syntax", "Unbalanced parentheses.")
    out.problems += problems.values()
    out.columns = list(dict.fromkeys(out.columns))
    out.parameters = list(dict.fromkeys(out.parameters))
    return out


def _function(name: str, context: str, window_ok: bool, problem: object) -> None:
    assert callable(problem)
    if name in SCALAR_FUNCTIONS:
        return
    if name in SQL_VIEW_ONLY:
        problem("function", f"{name} works in SQL views only.")
    elif name in AGGREGATES and context == "having" or name in WINDOW_FUNCTIONS and window_ok:
        return
    elif name in AGGREGATES:
        problem("aggregate", f"{name} belongs in an aggregation node.")
    elif name in WINDOW_FUNCTIONS:
        problem("window_function", f"{name} is a window function.")
    else:
        problem("function", f"{name} is not in SAP's list of supported functions.")


def fixed_columns(text: str) -> set[str]:
    """Columns a filter fixes to one value, such as SPRAS = 'E'. Only for plain AND conditions."""
    tokens, error = _tokens(text)
    if error or any(k == "word" and v.upper() in {"OR", "NOT", "CASE", "BETWEEN"} for k, v in tokens):
        return set()
    if any(v == "(" for _, v in tokens):
        return set()
    fixed: set[str] = set()
    part: list[tuple[str, str]] = []
    for token in [*tokens, ("word", "AND")]:
        if token[0] == "word" and token[1].upper() == "AND":
            if len(part) == 3 and part[1][1] == "=" and part[0][0] in {"word", "quoted"} and part[2][0] in {"string", "number", "param"}:
                fixed.add(part[0][1].strip('"'))
            part = []
        else:
            part.append(token)
    return fixed
