"""The three read-only tools the AI model may call.

Arguments come from the model and are always validated here. Results are
summaries only: no raw rows, no code execution and no dataset changes.
"""
import json
import math

import pandas as pd

from .data_analyzer import analyze
from .data_cleaner import quality
from .data_query import (DATE_PARTS, FUNCTIONS, MAX_FILTERS, MAX_GROUPS, MAX_LIMIT, MAX_METRICS,
                         MISSING_LABEL, OPERATORS, aggregate)

MAX_RESULT_CHARS = 12_000
MAX_TEXT_CHARS = 200
MAX_WARNING_CHARS = 400
MAX_STATISTICS_COLUMNS = 10
MAX_TOP_VALUES = 10
MAX_CHARTS = 3
MAX_TITLE_CHARS = 120
CHART_TYPES = ('bar', 'line', 'pie')


def _object(properties, required):
    return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}


def _tool(name, description, parameters):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': parameters}}


_COLUMN = {'type': 'string', 'description': 'Exact column name from the dataset information.'}

TOOLS = [
    _tool('get_quality',
          'Data quality summary: duplicate rows and, for each column with an issue, missing values, '
          'constant values, or numbers stored as text.',
          _object({}, [])),
    _tool('get_statistics',
          'Descriptive statistics for chosen columns: count, mean, median, quartiles and standard deviation for '
          'numerical columns, most frequent values for categorical columns, range for date columns, and '
          'correlations between the chosen numerical columns.',
          _object({'columns': {'type': 'array', 'items': _COLUMN, 'minItems': 1,
                               'maxItems': MAX_STATISTICS_COLUMNS}}, ['columns'])),
    _tool('query_data',
          'Filter, group and aggregate all matching rows, then sort and limit the groups. Use this for every total, '
          'average, count, ranking, share, comparison and trend. Output columns are named <function>_<column> '
          '(or "count" for a row count), and grouped sum and count metrics also return <metric>_percent, the share '
          'of the overall value. Groups are named <column> or <column>_<date_part>. "overall" covers all matched '
          'rows, even when the groups are truncated. Grouping by a date_part also returns "date_summary": the first, '
          'last, highest and lowest group of each metric over all matched groups.',
          _object({
              'metrics': {'type': 'array', 'minItems': 1, 'maxItems': MAX_METRICS, 'items': _object({
                  'function': {'type': 'string', 'enum': list(FUNCTIONS)},
                  'column': {'type': 'string', 'description': 'Omit only for count, to count rows. sum, average and '
                             'median need a numerical column; min and max also accept dates.'},
              }, ['function'])},
              'group_by': {'type': 'array', 'maxItems': MAX_GROUPS, 'items': _object({
                  'column': _COLUMN,
                  'date_part': {'type': 'string', 'enum': list(DATE_PARTS), 'description': 'Date columns only.'},
              }, ['column'])},
              'filters': {'type': 'array', 'maxItems': MAX_FILTERS, 'description': 'Combined with AND.',
                          'items': _object({
                              'column': _COLUMN,
                              'operator': {'type': 'string', 'enum': list(OPERATORS)},
                              'value': {'description': 'Text (case-sensitive), number, true/false, or a full date such '
                                        'as "2025-03-31"; a list for "in"; omit for is_missing and not_missing.'},
                          }, ['column', 'operator'])},
              'sort': {**_object({'by': {'type': 'string', 'description': 'An output column name.'},
                                  'direction': {'type': 'string', 'enum': ['asc', 'desc']}}, ['by', 'direction']),
                       'description': 'Default: chronological with a date_part, otherwise first metric descending.'},
              'limit': {'type': 'integer', 'minimum': 1, 'maximum': MAX_LIMIT,
                        'description': 'Groups to return. Default 100 with a date_part, otherwise 20.'},
              'chart': {**_object({'type': {'type': 'string', 'enum': list(CHART_TYPES)},
                                   'title': {'type': 'string', 'maxLength': MAX_TITLE_CHARS}}, ['type', 'title']),
                        'description': 'Also show this result to the user as a chart. Needs group_by: one or two '
                        'columns for bar and line, one for pie. With two, use a single metric.'},
          }, ['metrics'])),
]


def _dump(payload):
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _clip(value, length=MAX_TEXT_CHARS):
    return value[:length - 1] + '…' if isinstance(value, str) and len(value) > length else value


def _round(value, percent=False):
    """Shorten floats without hiding small values."""
    if not isinstance(value, float):
        return value
    if not math.isfinite(value):
        return None
    if percent or abs(value) >= 100:
        value = round(value, 2)
    else:
        value = round(value, 4) if abs(value) >= 1 else float(f'{value:.4g}')
    return int(value) if value.is_integer() else value


def _fit(payload, key):
    """Shorten payload[key] until the result fits, and say so explicitly."""
    total = len(payload[key])
    size = len(_dump(payload))
    while size > MAX_RESULT_CHARS and payload[key]:
        payload[key] = payload[key][:int(len(payload[key]) * min(0.9, MAX_RESULT_CHARS / size))]
        payload['result_cut'] = f'Too large to send in full: only the first {len(payload[key])} of {total} {key} are included.'
        size = len(_dump(payload))
    if size > MAX_RESULT_CHARS:
        raise ValueError('The result is too large to return. Ask for fewer columns or groups.')
    return payload


def _check_arguments(arguments, allowed, required=()):
    unknown = [_clip(str(name), 40) for name in arguments if name not in allowed]
    if unknown:
        raise ValueError(f'Unknown argument: {", ".join(unknown)}. Allowed: {", ".join(allowed) or "none"}.')
    for name in required:
        if arguments.get(name) is None:
            raise ValueError(f'The {name} argument is required.')


def _reject_constant(name):
    raise ValueError(name)


def _check_chart(chart, group_by):
    if not isinstance(chart, dict) or set(chart) != {'type', 'title'}:
        raise ValueError('chart needs exactly: type, title.')
    if chart['type'] not in CHART_TYPES:
        raise ValueError(f'Unsupported chart type. Choose one of: {", ".join(CHART_TYPES)}.')
    if not isinstance(chart['title'], str) or not 1 <= len(chart['title'].strip()) <= MAX_TITLE_CHARS:
        raise ValueError(f'The chart title must be text of 1 to {MAX_TITLE_CHARS} characters.')
    if not group_by:
        raise ValueError('A chart needs group_by.')


_FUNCTION_LABELS = {'sum': 'Total', 'average': 'Average', 'median': 'Median', 'min': 'Lowest', 'max': 'Highest',
                    'count': 'Number of values in', 'distinct_count': 'Number of different values in'}


def column_labels(result, metrics, group_by):
    """Map each output column to a readable name; the columns themselves keep their keys."""
    labels = {}
    for name, item in zip(result['columns'], group_by):
        labels[name] = f'{item["column"]} ({item["date_part"]})' if item.get('date_part') else item['column']
    for name, item in zip(result['overall'], metrics):
        labels[name] = f'{_FUNCTION_LABELS[item["function"]]} {item["column"]}' if item.get('column') else 'Number of rows'
    previous = None
    for name in result['columns']:  # A percentage column directly follows its metric.
        if name not in labels:
            labels[name] = f'{labels[previous]} (% of overall)'
        previous = name
    return labels


def _map_summary(summary, change_value, change_label):
    """Copy a date summary with its values and group labels converted."""
    def convert(node, key=None):
        if isinstance(node, dict):
            return {name: convert(item, name) for name, item in node.items()}
        if isinstance(node, list):
            return [convert(item, key) for item in node]
        return change_value(node) if key == 'value' else change_label(node) if key in {'group', 'groups'} else node
    return convert(summary)


def _rounded(result, group_count):
    """Round metric columns; group labels must stay exact."""
    percents = {name for name in result['columns'][group_count:] if name not in result['overall']}
    metrics = set(result['overall'])
    rows = [{name: _round(value, name in percents) if name in metrics or name in percents else value
             for name, value in row.items()} for row in result['rows']]
    rounded = {**result, 'rows': rows, 'overall': {name: _round(value) for name, value in result['overall'].items()}}
    if 'date_summary' in result:
        rounded['date_summary'] = _map_summary(result['date_summary'], _round, lambda label: label)
    return rounded


def build_chart(result, chart, group_by, names):
    """Build Plotly data and layout from an aggregate result, or explain why not."""
    rows, kind = result['rows'], chart['type']
    groups, metrics = result['columns'][:len(group_by)], list(result['overall'])
    if not rows:
        raise ValueError('there are no groups to show')
    if any(isinstance(row[name], str) for row in rows for name in metrics):
        raise ValueError('only numerical metrics can be charted')
    # Plotly reads a little HTML in titles, so drop the brackets.
    layout = {'title': chart['title'].strip().replace('<', '').replace('>', '')}
    if kind == 'pie':
        if len(groups) != 1 or len(metrics) != 1:
            raise ValueError('a pie chart needs exactly one group and one metric')
        values = [row[metrics[0]] for row in rows]
        if result['truncated']:
            raise ValueError('a pie chart would hide the groups that were cut off; use a bar chart or a higher limit')
        if any(value is None or value < 0 for value in values) or not any(values):
            raise ValueError('a pie chart needs values that are not negative, empty or all zero; use a bar chart')
        return {'data': [{'labels': [row[groups[0]] for row in rows], 'values': values, 'type': 'pie', 'hole': 0.35}],
                'layout': layout}
    if len(groups) == 2 and len(metrics) != 1:
        raise ValueError('a chart with two groups supports one metric')

    # Put time on the x axis when there is a date part.
    x_index = next((i for i, item in enumerate(group_by) if item.get('date_part')), 0)
    x_name = groups[x_index]
    labels = list(dict.fromkeys(row[x_name] for row in rows))
    if group_by[x_index].get('date_part') or (
            kind == 'line' and all(not isinstance(label, str) or label == MISSING_LABEL for label in labels)):
        labels.sort(key=lambda label: (label == MISSING_LABEL, 0 if label == MISSING_LABEL else label))
    style = {'type': 'scatter', 'mode': 'lines+markers'} if kind == 'line' else {'type': 'bar'}

    def trace(name, values):
        return {'x': labels, 'y': [values.get(label) for label in labels], 'name': str(name), **style}

    if len(groups) == 2:
        series = {}
        for row in rows:
            series.setdefault(row[groups[1 - x_index]], {})[row[x_name]] = row[metrics[0]]
        data = [trace(name, values) for name, values in series.items()]
    else:
        data = [trace(names[name], {row[x_name]: row[name] for row in rows}) for name in metrics]
    # Months and days are real dates, which keeps gaps visible; other labels are categories.
    real_dates = group_by[x_index].get('date_part') in {'month', 'day'} and MISSING_LABEL not in labels
    layout |= {'xaxis': {'title': names[x_name], 'automargin': True, 'type': 'date' if real_dates else 'category'},
               'yaxis': {'title': names[metrics[0]] if len(metrics) == 1 else 'Value', 'automargin': True}}
    if kind == 'bar':
        layout['barmode'] = 'group'
    return {'data': data, 'layout': layout}


class ToolSession:
    """Runs tools against one frame and collects what the user should see."""

    def __init__(self, frame, cache):
        self.frame, self.cache = frame, cache
        self.charts, self.evidence, self.tools_used, self.warnings = [], [], [], []

    def run(self, name, raw_arguments):
        """Run one tool call; problems come back as JSON the model can act on."""
        handlers = {'get_quality': self._get_quality, 'get_statistics': self._get_statistics,
                    'query_data': self._query_data}
        try:
            if name not in handlers:
                raise ValueError(f'Unknown tool. Available tools: {", ".join(handlers)}.')
            try:
                arguments = json.loads(raw_arguments or '{}', parse_constant=_reject_constant)
            except ValueError:
                raise ValueError('The arguments were not valid JSON. Send them again as one JSON object.') from None
            if not isinstance(arguments, dict):
                raise ValueError('The arguments must be one JSON object.')
            output = _dump(handlers[name](arguments))
        except ValueError as exc:
            return _dump({'error': _clip(str(exc), 600)})
        except Exception:  # The details may contain dataset values, so do not log or return them.
            return _dump({'error': 'The tool could not complete this request. Try a different one.'})
        self.tools_used.append(name)
        return output

    def _note(self, warnings):
        """Keep warnings for the user and return the version for the model."""
        self.warnings += [text for text in warnings if text not in self.warnings]
        return [_clip(text, MAX_WARNING_CHARS) for text in warnings]

    def _get_quality(self, arguments):
        _check_arguments(arguments, ())
        report = quality(self.frame)
        issues = []
        for row in report['columns']:
            issue = {'column': _clip(row['column'])}
            if row['missing']:
                issue |= {'missing': row['missing'], 'missing_percent': row['missing_percent']}
            if row['constant']:
                issue['constant'] = True
            if row['suspicious_type']:
                issue['numbers_stored_as_text'] = True
            if len(issue) > 1:
                issues.append(issue)
        return _fit({'rows': len(self.frame), 'duplicate_rows': report['duplicate_rows'],
                     'columns_checked': len(report['columns']),
                     'columns_without_issues': len(report['columns']) - len(issues),
                     'columns_with_issues': issues}, 'columns_with_issues')

    def _get_statistics(self, arguments):
        _check_arguments(arguments, ('columns',), ('columns',))
        names = arguments['columns']
        if not isinstance(names, list) or not 1 <= len(names) <= MAX_STATISTICS_COLUMNS:
            raise ValueError(f'columns must be a list of 1 to {MAX_STATISTICS_COLUMNS} column names.')
        warnings, frame = [], {}
        for name in names:
            column = self.cache.column(name, warnings)
            if name in frame:
                raise ValueError('Choose each column only once.')
            # Reuse parsed dates and cleaned numbers instead of converting them again.
            frame[name] = column.values if column.kind in {'number', 'date'} else \
                self.frame[self.cache.names[name]].reset_index(drop=True)
        result = analyze(pd.DataFrame(frame))
        details = []
        for name in names:
            detail = {'column': name, 'type': self.cache.type(name), 'missing': int(frame[name].isna().sum())}
            if name in result['numerical']:
                detail |= {key: _round(value) for key, value in result['numerical'][name].items()}
            elif name in result['categorical']:
                stats = result['categorical'][name]
                top = stats['frequencies'][:MAX_TOP_VALUES]
                detail |= {'distinct': stats['unique'],
                           'top_values': [[_clip(item['value'], 100), item['count']] for item in top]}
                if stats['unique'] > len(top):
                    detail['top_values_cut'] = f'Only the {len(top)} most frequent of {stats["unique"]} values are listed.'
            elif name in result['dates']:
                detail |= result['dates'][name]
            else:
                detail['note'] = 'No statistics: this is an identifier or has no values.'
            details.append(detail)
        numeric = [name for name in names if name in result['correlation']]
        correlations = [[a, b, _round(result['correlation'][a][b])]
                        for i, a in enumerate(numeric) for b in numeric[i + 1:]]
        return _fit({'rows': len(self.frame), 'columns': details, 'correlations': correlations,
                     'warnings': self._note(warnings)}, 'columns')

    def _query_data(self, arguments):
        allowed = ('metrics', 'group_by', 'filters', 'sort', 'limit', 'chart')
        _check_arguments(arguments, allowed, ('metrics',))
        arguments = {name: value for name, value in arguments.items() if value is not None}
        query = {name: value for name, value in arguments.items() if name != 'chart'}
        chart, group_by = arguments.get('chart'), query.get('group_by') or []
        if chart is not None:
            _check_chart(chart, group_by)
        result = _rounded(aggregate(self.frame, cache=self.cache, **query), len(group_by))

        labels = column_labels(result, query['metrics'], group_by)
        rows = [[_clip(row[name]) for name in result['columns']] for row in result['rows']]
        payload = {**result, 'rows': rows}
        payload['warnings'] = [_clip(text, MAX_WARNING_CHARS) for text in result['warnings']]
        if 'date_summary' in result:
            payload['date_summary'] = _map_summary(result['date_summary'], _clip, _clip)
        if any(isinstance(value, str) and len(value) > MAX_TEXT_CHARS for row in result['rows'] for value in row.values()):
            payload['text_cut'] = f'Text longer than {MAX_TEXT_CHARS} characters was shortened and ends with "…".'
        figure = None
        if chart is not None:
            try:
                if len(self.charts) >= MAX_CHARTS:
                    raise ValueError(f'the limit of {MAX_CHARTS} charts was reached')
                figure = build_chart(result, chart, group_by, labels)
                payload['chart'] = f'The {chart["type"]} chart is shown to the user with all {len(rows)} returned groups.'
            except ValueError as exc:
                payload['chart'] = f'Not created: {exc}.'
        payload = _fit(payload, 'rows')
        # Record only once the model has a usable result.
        if figure is not None:
            self.charts.append(figure)
        self.evidence.append({'tool': 'query_data', 'arguments': arguments, 'labels': labels, 'result': result})
        self._note(result['warnings'])
        return payload
