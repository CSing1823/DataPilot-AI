"""Validated filter, group and aggregate queries over a dataset.

Column names and values are only ever used as data: nothing here evaluates
expressions, and the input DataFrame is never modified.
"""
from dataclasses import dataclass
from datetime import date, datetime
from difflib import get_close_matches
import math
import re
from threading import RLock

import numpy as np
import pandas as pd

from .data_processor import json_value
from .data_profiler import column_types

FUNCTIONS = ('sum', 'average', 'median', 'min', 'max', 'count', 'distinct_count')
DATE_PARTS = ('year', 'quarter', 'month', 'week', 'day')
OPERATORS = ('eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'in', 'contains', 'is_missing', 'not_missing')
MAX_METRICS, MAX_GROUPS, MAX_FILTERS, MAX_LIMIT = 5, 2, 10, 100
DEFAULT_LIMIT, DEFAULT_DATE_PART_LIMIT = 20, 100
MAX_HINTS, MAX_HINT_CANDIDATES = 5, 5000
MAX_TIES = 5
MISSING_LABEL = '(missing)'

_SHORT_DATE = r'^\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](?:\d{4}|\d{2})(?!\d)'
_FULL_DATE = re.compile(
    r'^\s*(?:\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}(?!\d)|\d{8}(?!\d)|\d{1,2}[/.\-]\d{1,2}[/.\-](?:\d{4}|\d{2})(?!\d)'
    r'|(?=.*[A-Za-z]{3})(?=.*\b\d{4}\b)(?=.*\b\d{1,2}(?:st|nd|rd|th)?\b))', re.IGNORECASE)
_HAS_TIME = re.compile(r':|\dT\d|\d\s*[ap]m\b', re.IGNORECASE)


@dataclass
class _Column:
    """One dataset column converted to a single comparable type."""
    name: str
    type: str            # The project-wide type from column_types().
    kind: str            # How values are stored: number, date, boolean or text.
    values: pd.Series
    timezone: object = None
    whole_days: bool = False

    def output(self, value):
        """Convert one stored value to a JSON-safe value."""
        if pd.isna(value):
            return None
        if self.kind == 'date':
            return value.date().isoformat() if self.whole_days else value.isoformat()
        if self.kind == 'boolean':
            return bool(value)
        return _number(value) if self.kind == 'number' else str(value)


def _number(value):
    value = json_value(value)
    return None if isinstance(value, float) and not math.isfinite(value) else value


def _is_number(value):
    return isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool)


def _warn(warnings, message):
    if message not in warnings:
        warnings.append(message)


def _items(value, label, minimum, maximum):
    value = [] if value is None else value
    if not isinstance(value, (list, tuple)) or not minimum <= len(value) <= maximum:
        raise ValueError(f'{label} must be a list of {minimum} to {maximum} items.')
    return value


def _check_keys(item, label, required, optional=()):
    if not isinstance(item, dict):
        raise ValueError(f'Each {label} must be an object.')
    missing = [key for key in required if key not in item]
    unknown = [str(key) for key in item if key not in (*required, *optional)]
    if missing:
        raise ValueError(f'Each {label} needs: {", ".join(missing)}.')
    if unknown:
        raise ValueError(f'Unknown {label} setting: {", ".join(unknown)}.')


def _choice(value, choices, label):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f'Unsupported {label}. Choose one of: {", ".join(choices)}.')
    return value


def _to_dates(values):
    """Parse like the rest of the project; return naive dates, timezone, mixed timezones."""
    mixed = False
    try:
        parsed = pd.to_datetime(values, errors='coerce', format='mixed')
    except ValueError:  # Mixed UTC offsets cannot share one local clock.
        mixed = True
        parsed = pd.to_datetime(values, errors='coerce', format='mixed', utc=True)
    timezone = parsed.dt.tz
    return (parsed.dt.tz_localize(None) if timezone is not None else parsed), timezone, mixed


def _warn_ambiguous(raw, parsed, name, warnings):
    """Report day/month strings that could be read either way."""
    text = raw[raw.map(lambda value: isinstance(value, str))]
    if text.empty:
        return
    parts = text.astype(str).str.extract(_SHORT_DATE).dropna().astype(int)
    first, second = parts[0], parts[1]
    ambiguous = parts[first.between(1, 12) & second.between(1, 12) & (first != second)
                      & parsed.loc[parts.index].notna()]
    if ambiguous.empty:
        return
    example = ambiguous.index[0]
    order = 'month/day' if parsed[example].month == ambiguous.loc[example, 0] else 'day/month'
    message = (f'{len(ambiguous):,} date value(s) in {name} are ambiguous and were read as {order}: '
               f'"{raw[example].strip()}" was read as {parsed[example].date().isoformat()}.')
    day_first = parts[first.between(13, 31) & second.between(1, 12)]
    if len(day_first):
        message += (f' {len(day_first):,} other value(s), such as "{raw[day_first.index[0]].strip()}", can only be '
                    'day/month, so the date order is inconsistent and results by date may be wrong.')
    _warn(warnings, message)


class ColumnCache:
    """Converted columns and types for exactly one frame, reusable across queries.

    The frame is only read. Drop the cache together with the frame; a new frame
    always needs a new cache.
    """

    def __init__(self, df):
        self.frame = df
        self.names = {str(name): name for name in df.columns}
        self._lock = RLock()  # Held while converting, so a column is never parsed twice.
        self._types, self._columns = {}, {}

    def type(self, name):
        """Return the project-wide type of one known column."""
        with self._lock:
            if name not in self._types:
                try:
                    self._types[name] = column_types(self.frame[[self.names[name]]])[name]
                except ValueError as exc:
                    raise ValueError(f'{name} mixes different timezones, so its type could not be determined.') from exc
            return self._types[name]

    def column(self, name, warnings):
        """Return one converted column, repeating any warnings about its data."""
        self.check_name(name)
        with self._lock:
            if name not in self._columns:
                found = []
                self._columns[name] = (self._convert(name, found), tuple(found))
            column, found = self._columns[name]
        for message in found:
            _warn(warnings, message)
        return column

    def check_name(self, name):
        if not isinstance(name, str):
            raise ValueError('Column names must be text.')
        if name not in self.names:
            folded = {}
            for known in self.names:
                folded.setdefault(known.casefold(), known)
            matches = [folded[match] for match in get_close_matches(name.casefold(), list(folded), n=3)]
            hint = f' Did you mean: {", ".join(matches)}?' if matches else ''
            raise ValueError(f'Column "{name}" was not found.{hint}')

    def _convert(self, name, warnings):
        column_type = self.type(name)
        raw = self.frame[self.names[name]].reset_index(drop=True)
        present = raw.dropna()
        if pd.api.types.is_bool_dtype(raw) or (
                raw.dtype == object and len(present) and present.map(lambda v: isinstance(v, (bool, np.bool_))).all()):
            return _Column(name, column_type, 'boolean', raw.astype(object).where(raw.notna(), np.nan).astype(float))
        if column_type == 'date':
            return self._convert_date(name, raw, warnings)
        if pd.api.types.is_numeric_dtype(raw):
            if not isinstance(raw.dtype, np.dtype):  # Nullable pandas types.
                raw = raw.astype(float if raw.hasnans or raw.dtype.kind == 'f' else 'int64')
            return _Column(name, column_type, 'number', self._drop_infinite(name, raw, warnings))
        if raw.dtype == object:
            raw = self._drop_infinite(name, raw, warnings)
        return _Column(name, column_type, 'text', raw.map(str, na_action='ignore'))

    @staticmethod
    def _convert_date(name, raw, warnings):
        parsed, timezone, mixed = _to_dates(raw)
        if mixed:
            _warn(warnings, f'{name} mixes different timezones; its values were converted to UTC.')
        failed = int((raw.notna() & parsed.isna()).sum())
        if failed:
            _warn(warnings, f'{failed:,} value(s) in {name} could not be read as dates and were treated as missing.')
        if not pd.api.types.is_datetime64_any_dtype(raw):
            _warn_ambiguous(raw, parsed, name, warnings)
        whole_days = bool((parsed.dropna() == parsed.dropna().dt.normalize()).all())
        return _Column(name, 'date', 'date', parsed, timezone, whole_days)

    @staticmethod
    def _drop_infinite(name, values, warnings):
        if values.dtype == object:
            infinite = values.map(lambda v: isinstance(v, (float, np.floating)) and math.isinf(v)).astype(bool)
        else:
            infinite = pd.Series(np.isinf(values.to_numpy()), index=values.index)
        if not infinite.any():
            return values
        _warn(warnings, f'{int(infinite.sum()):,} infinite value(s) in {name} were treated as missing.')
        return values.mask(infinite)


def _date_bounds(value, column, warnings):
    """Return (start, end): a whole day for a plain date, else one instant."""
    problem = f'The filter on {column.name} needs a full date such as "2025-03-31".'
    if isinstance(value, str):
        if not _FULL_DATE.match(value):
            raise ValueError(problem)
        whole_day = not _HAS_TIME.search(value)
    elif isinstance(value, date):
        whole_day = not isinstance(value, datetime)
    else:
        raise ValueError(problem)
    raw = pd.Series([value], dtype=object)
    parsed, timezone, _ = _to_dates(raw)
    start = parsed[0]
    if pd.isna(start):
        raise ValueError(problem)
    if timezone is not None:
        if column.timezone is None:
            raise ValueError(f'{column.name} has no timezone; remove the timezone from the filter value.')
        start = start.tz_localize(timezone).tz_convert(column.timezone).tz_localize(None)
    _warn_ambiguous(raw, parsed, f'the filter on {column.name}', warnings)
    return start, start + pd.Timedelta(days=1) if whole_day else None


def _compare(column, operator, value, warnings):
    """Compare a column with one validated value; missing values never match."""
    values = column.values
    if column.kind == 'date':
        start, end = _date_bounds(value, column, warnings)
        if operator == 'eq':
            return values == start if end is None else (values >= start) & (values < end)
        if operator == 'gt':
            return values > start if end is None else values >= end
        if operator == 'lte':
            return values <= start if end is None else values < end
        return values >= start if operator == 'gte' else values < start
    if column.kind == 'number':
        try:
            valid = _is_number(value) and math.isfinite(value)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError(f'The filter on {column.name} needs a number.')
    elif column.kind == 'boolean':
        if not isinstance(value, (bool, np.bool_)):
            raise ValueError(f'The filter on {column.name} needs true or false.')
        value = float(value)
    elif not isinstance(value, str):
        raise ValueError(f'The filter on {column.name} needs text.')
    return {'eq': values.eq, 'gt': values.gt, 'gte': values.ge, 'lt': values.lt, 'lte': values.le}[operator](value)


def _clip(text, length=80):
    return text if len(text) <= length else text[:length - 1] + '…'


def _warn_no_match(column, value, warnings):
    """Suggest real values when a text filter matches nothing; never apply them."""
    counts = column.values.value_counts()
    wanted = value.strip().casefold()
    close = [text for text in counts.index if text.strip().casefold() == wanted]
    folded = {}
    for text in counts.index[:MAX_HINT_CANDIDATES]:  # Most frequent first; bounds the fuzzy search.
        folded.setdefault(text.strip().casefold(), text)
    for match in get_close_matches(wanted, list(folded), n=MAX_HINTS):
        if folded[match] not in close:
            close.append(folded[match])
    hint = ', '.join(f'"{_clip(text)}"' for text in close[:MAX_HINTS])
    _warn(warnings, f'No value in {column.name} is exactly "{_clip(value)}". '
                    + (f'Close values: {hint}.' if hint else 'No close values were found.'))


def _equals(column, value, warnings):
    """Match one filter value exactly, with a hint when text matches nothing."""
    mask = _compare(column, 'eq', value, warnings)
    if column.kind == 'text' and not mask.any():
        _warn_no_match(column, value, warnings)
    return mask


def _filter_mask(item, columns, warnings):
    _check_keys(item, 'filter', ('column', 'operator'), ('value',))
    column = columns.column(item['column'], warnings)
    operator = _choice(item['operator'], OPERATORS, 'filter operator')
    value = item.get('value')
    present = column.values.notna()
    if operator in {'is_missing', 'not_missing'}:
        if value is not None:
            raise ValueError(f'The {operator} filter does not take a value.')
        return present if operator == 'not_missing' else ~present
    if value is None:
        raise ValueError(f'The {operator} filter on {column.name} needs a value. Use is_missing to find missing values.')
    if operator in {'gt', 'gte', 'lt', 'lte'} and column.kind not in {'number', 'date'}:
        raise ValueError(f'The {operator} filter needs a numerical or date column; {column.name} is {column.type}.')
    if operator == 'contains':
        if column.kind != 'text':
            raise ValueError(f'The contains filter needs a text column; {column.name} is {column.type}.')
        if not isinstance(value, str) or not value:
            raise ValueError('The contains filter needs some text to look for.')
        return column.values.map(lambda text: value in text, na_action='ignore').eq(True) & present
    if operator == 'in':
        if not isinstance(value, (list, tuple)) or not value:
            raise ValueError(f'The in filter on {column.name} needs a list with at least one value.')
        mask = pd.Series(False, index=column.values.index)
        for option in value:
            mask |= _equals(column, option, warnings)
        return mask
    if operator == 'ne':
        excluded = int((~present).sum())
        if excluded:
            _warn(warnings, f'{excluded:,} row(s) with no value in {column.name} were left out by the ne filter.')
        return present & ~_compare(column, 'eq', value, warnings)
    return _equals(column, value, warnings) if operator == 'eq' else _compare(column, operator, value, warnings)


def _date_part(values, part):
    """Return a sortable key that always keeps the year, and its label function."""
    if part == 'day':
        return values.dt.normalize(), lambda key: key.date().isoformat()
    if part == 'week':
        iso = values.dt.isocalendar().astype(float)
        return iso['year'] * 100 + iso['week'], lambda key: f'{int(key) // 100:04d}-W{int(key) % 100:02d}'
    year = values.dt.year
    if part == 'year':
        return year, int
    if part == 'quarter':
        return year * 10 + values.dt.quarter, lambda key: f'{int(key) // 10:04d}-Q{int(key) % 10}'
    return year * 100 + values.dt.month, lambda key: f'{int(key) // 100:04d}-{int(key) % 100:02d}'


def _group_codes(column, part, matched, warnings):
    """Number the groups in natural order with missing values last."""
    values = column.values[matched]
    if part:
        values, label = _date_part(values, part)
    elif column.kind == 'number' and values.dtype.kind == 'f' and (values.dropna() % 1 == 0).all():
        label = int  # A year column with gaps is stored as 2025.0.
    else:
        label = column.output
    codes, uniques = pd.factorize(values, sort=True)
    labels = [label(value) for value in uniques]
    has_missing = bool((codes == -1).any())
    if has_missing:
        missing_label, suffix = MISSING_LABEL, 2
        while missing_label in labels:
            missing_label = f'(missing {suffix})'
            suffix += 1
        if missing_label != MISSING_LABEL:
            _warn(warnings, f'{column.name} contains the text "{MISSING_LABEL}", so rows with no value '
                            f'are labelled "{missing_label}".')
        codes = np.where(codes == -1, len(labels), codes)
        labels.append(missing_label)
    return codes.astype('int64'), labels, has_missing


def _calculate(values, function, codes=None):
    """Calculate one metric overall, or per group when codes are given."""
    target = values if codes is None else values.groupby(codes, sort=True)
    if function == 'sum':
        return target.sum(min_count=1)
    return getattr(target, {'average': 'mean', 'distinct_count': 'nunique'}.get(function, function))()


def _metric(item, columns, warnings):
    """Validate a metric and return (column or None, function)."""
    _check_keys(item, 'metric', ('function',), ('column',))
    function = _choice(item['function'], FUNCTIONS, 'metric function')
    if item.get('column') is None:
        if function != 'count':
            raise ValueError(f'The {function} metric needs a column.')
        return None, function
    column = columns.column(item['column'], warnings)
    if function in {'sum', 'average', 'median'} and column.type != 'numerical':
        raise ValueError(f'The {function} metric needs a numerical column; {column.name} is {column.type}.')
    if function in {'min', 'max'} and column.type not in {'numerical', 'date'}:
        raise ValueError(f'The {function} metric needs a numerical or date column; {column.name} is {column.type}.')
    return column, function


def _date_summary(table, group_names, group_specs, grouped, metric_names, outputs):
    """Find the first, last, highest and lowest group of each metric over all groups.

    Rows without a date are not a period, so they are left out and counted. With
    two group columns, many groups share the first date, so only the highest and
    lowest are given.
    """
    dated = np.ones(len(table), dtype=bool)
    for name, (_, part), (_, labels, has_missing) in zip(group_names, group_specs, grouped):
        if part and has_missing:
            dated &= (table[name] != len(labels) - 1).to_numpy()
    periods = table[dated]  # Already in natural, and so chronological, order.
    if periods.empty:
        return None

    def label(position):
        found = [labels[periods[name].iloc[position]] for name, (_, labels, _) in zip(group_names, grouped)]
        return found[0] if len(found) == 1 else found

    summary = {'groups_covered': len(periods)}
    if len(periods) < len(table):
        summary['groups_without_date'] = len(table) - len(periods)
    summary['metrics'] = {}
    for name in metric_names:
        values, item = periods[name], {}
        present = values.dropna()
        if len(group_names) == 1:
            for key, position in (('first', 0), ('last', -1)):
                item[key] = {'group': label(position), 'value': outputs[name](values.iloc[position])}
        for key, function in (('highest', 'max'), ('lowest', 'min')):
            item[key] = None
            if len(present):
                target = getattr(present, function)()
                positions = np.flatnonzero((values == target).to_numpy())
                item[key] = {'value': outputs[name](target), 'groups': [label(p) for p in positions[:MAX_TIES]],
                             'group_count': len(positions)}
        if len(present) < len(values):
            item['empty_groups'] = len(values) - len(present)
        summary['metrics'][name] = item
    return summary


def aggregate(df, metrics, group_by=None, filters=None, sort=None, limit=None, cache=None):
    """Filter, group and aggregate every matching row, then sort and limit.

    metrics:  [{column, function}]; group_by: [{column, date_part?}];
    filters:  [{column, operator, value}]; sort: {by, direction: asc|desc}.
    limit defaults to 100 when grouping by a date_part, otherwise 20. Pass the
    ColumnCache belonging to df to avoid re-parsing dates on repeated queries.
    Output columns are named "<function>_<column>" ("count" for a row count),
    "<metric>_percent", and "<column>" or "<column>_<date_part>" for groups.
    Grouping by a date_part adds "date_summary": the first, last, highest and
    lowest group of each metric over all matched groups, even when truncated.
    Invalid requests raise ValueError with a message that is safe to display.
    """
    metrics = _items(metrics, 'metrics', 1, MAX_METRICS)
    group_by = _items(group_by, 'group_by', 0, MAX_GROUPS)
    filters = _items(filters, 'filters', 0, MAX_FILTERS)
    if limit is None:
        by_date_part = any(isinstance(item, dict) and item.get('date_part') is not None for item in group_by)
        limit = DEFAULT_DATE_PART_LIMIT if by_date_part else DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f'limit must be a whole number from 1 to {MAX_LIMIT}.')
    warnings = []
    columns = ColumnCache(df) if cache is None else cache
    if columns.frame is not df:
        raise RuntimeError('The column cache belongs to a different frame.')
    metric_specs = [_metric(item, columns, warnings) for item in metrics]
    group_specs = []
    for item in group_by:
        _check_keys(item, 'group', ('column',), ('date_part',))
        column, part = columns.column(item['column'], warnings), item.get('date_part')
        if part is not None:
            _choice(part, DATE_PARTS, 'date part')
            if column.kind != 'date':
                raise ValueError(f'date_part needs a date column; {column.name} is {column.type}.')
        group_specs.append((column, part))

    # Name the output columns, keeping them unique even if the data has a column called "count".
    used = set()

    def unique_name(base):
        name, suffix = base, 2
        while name in used:
            name, suffix = f'{base}_{suffix}', suffix + 1
        used.add(name)
        return name

    if len({(column.name, part) for column, part in group_specs}) < len(group_specs):
        raise ValueError('Choose each group only once.')
    if len({(column and column.name, function) for column, function in metric_specs}) < len(metric_specs):
        raise ValueError('Choose each metric only once.')
    group_names = [unique_name(f'{column.name}_{part}' if part else column.name) for column, part in group_specs]
    metric_names, percent_names = [], {}
    for column, function in metric_specs:
        name = unique_name(f'{function}_{column.name}' if column else function)
        metric_names.append(name)
        if group_specs and function in {'sum', 'count'}:
            percent_names[name] = unique_name(f'{name}_percent')
    output_names = list(group_names)
    for name in metric_names:
        output_names += [name, percent_names[name]] if name in percent_names else [name]
    if sort is not None:
        _check_keys(sort, 'sort', ('by', 'direction'))
        _choice(sort['by'], output_names, 'sort column')
        _choice(sort['direction'], ('asc', 'desc'), 'sort direction')

    matched = np.ones(len(df), dtype=bool)
    for item in filters:
        matched &= _filter_mask(item, columns, warnings).to_numpy(dtype=bool)
    rows_matched = int(matched.sum())
    if not rows_matched:
        _warn(warnings, 'No rows matched the filters.' if filters else 'The dataset has no rows.')

    # Combine the group numbers; their order doubles as a deterministic tie-breaker.
    combined = np.zeros(rows_matched, dtype='int64')
    grouped = [_group_codes(column, part, matched, warnings) for column, part in group_specs]
    for codes, labels, _ in grouped:
        combined = combined * max(len(labels), 1) + codes
    group_keys = np.unique(combined) if group_specs else np.zeros(1, dtype='int64')
    table = pd.DataFrame(index=group_keys)  # Sortable values; group columns hold group numbers.
    remaining = group_keys
    for name, (_, labels, _) in reversed(list(zip(group_names, grouped))):
        table[name] = remaining % max(len(labels), 1)
        remaining = remaining // max(len(labels), 1)

    overall, outputs = {}, {}
    for (column, function), name in zip(metric_specs, metric_names):
        if column is None:
            values = pd.Series(np.ones(rows_matched, dtype='int64'))
        else:
            values = column.values[matched]
            missing = int(values.isna().sum())
            if missing:
                _warn(warnings, f'{missing:,} of {rows_matched:,} matched row(s) have no usable value in {column.name} '
                                'and were left out of its calculations.')
            if function == 'sum' and values.dtype.kind in 'iu' and len(values) and \
                    max(abs(float(values.min())), abs(float(values.max()))) * len(values) >= 2 ** 63:
                values = values.astype(float)  # Avoid silent 64-bit integer wrap-around.
        total = _calculate(values, function)
        results = _calculate(values, function, combined) if group_specs else pd.Series([total], index=group_keys)
        table[name] = results
        is_value = column is not None and function in {'min', 'max'}
        outputs[name] = column.output if is_value else _number
        overall[name] = outputs[name](total)
        if not is_value and any(isinstance(v, float) and math.isinf(v) for v in (total, *results)):
            _warn(warnings, f'{name} is too large to represent for at least one result and is shown as empty.')
        if name in percent_names:
            percent = percent_names[name]
            outputs[percent] = _number
            mixed = bool((results < 0).any() and (results > 0).any())
            if rows_matched and (overall[name] == 0 or mixed):
                reason = 'its groups include both positive and negative values' if mixed else 'its overall value is zero'
                _warn(warnings, f'Percentages for {name} are not available because {reason}.')
            table[percent] = np.nan if mixed or not overall[name] else results / total * 100

    if sort is not None:
        by, ascending = sort['by'], sort['direction'] == 'asc'
        sort_values = table[by]
        if by in group_names:  # Keep the missing group last in both directions.
            _, labels, has_missing = grouped[group_names.index(by)]
            if has_missing:
                sort_values = sort_values.mask(sort_values == len(labels) - 1)
        order = sort_values.reset_index(drop=True).sort_values(ascending=ascending, kind='stable').index
    elif any(part for _, part in group_specs):
        by_date = [name for name, (_, part) in zip(group_names, group_specs) if part]
        order = table.reset_index(drop=True).sort_values(by_date, kind='stable').index
    else:
        order = table[metric_names[0]].reset_index(drop=True).sort_values(ascending=False, kind='stable').index

    summary = None
    if any(part for _, part in group_specs):
        summary = _date_summary(table, group_names, group_specs, grouped, metric_names, outputs)
    total_groups = len(table)
    shown = table.iloc[order[:limit]]
    if total_groups > limit:
        _warn(warnings, f'Showing {limit:,} of {total_groups:,} groups; overall values cover all matched rows.')
    for name, (_, labels, _) in zip(group_names, grouped):
        outputs[name] = labels.__getitem__
    cells = [[outputs[name](value) for value in shown[name]] for name in output_names]
    return {
        'columns': output_names,
        'rows': [dict(zip(output_names, row)) for row in zip(*cells)],
        'rows_total': len(df), 'rows_matched': rows_matched,
        'total_groups': total_groups, 'returned_groups': len(shown),
        'truncated': total_groups > limit,
        'overall': overall, 'warnings': warnings,
        **({'date_summary': summary} if summary else {}),
    }
