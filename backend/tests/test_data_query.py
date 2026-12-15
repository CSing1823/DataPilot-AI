from datetime import date
import json
import unittest

import numpy as np
import pandas as pd

from services.data_query import aggregate


def metric(function, column=None):
    return {'function': function} if column is None else {'function': function, 'column': column}


def where(column, operator, *value):
    item = {'column': column, 'operator': operator}
    return {**item, 'value': value[0]} if value else item


class QueryTestCase(unittest.TestCase):
    def run_query(self, df, *args, **kwargs):
        """Every query must return strict JSON and leave the input untouched."""
        before = df.copy(deep=True)
        result = aggregate(df, *args, **kwargs)
        pd.testing.assert_frame_equal(df, before)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result['returned_groups'], len(result['rows']))
        for row in result['rows']:
            self.assertEqual(list(row), result['columns'])
        return result

    def assertWarns_(self, result, *fragments):
        self.assertTrue(any(all(part in text for part in fragments) for text in result['warnings']),
                        f'{fragments} not in {result["warnings"]}')


class MetricTests(QueryTestCase):
    def setUp(self):
        self.df = pd.DataFrame({
            'region': ['North', 'North', 'South', 'South', 'South'],
            'sales': [10, 20, 5, 5, 20],
            'when': ['2025-01-05', '2025-01-01', '2025-02-01', '2025-03-09', '2025-02-02'],
        })

    def test_every_function_overall_and_grouped(self):
        # North: 10, 20. South: 5, 5, 20. All: 10, 20, 5, 5, 20.
        expected = {'sum': (60, 30, 30), 'average': (12, 15, 10), 'median': (10, 15, 5),
                    'min': (5, 10, 5), 'max': (20, 20, 20), 'count': (5, 2, 3), 'distinct_count': (3, 2, 2)}
        for function, (overall, north, south) in expected.items():
            with self.subTest(function=function):
                name = f'{function}_sales'
                single = self.run_query(self.df, [metric(function, 'sales')])
                self.assertEqual(single['columns'], [name])
                self.assertEqual(single['rows'], [{name: overall}])
                self.assertEqual((single['total_groups'], single['truncated']), (1, False))
                grouped = self.run_query(self.df, [metric(function, 'sales')], [{'column': 'region'}])
                self.assertEqual({row['region']: row[name] for row in grouped['rows']},
                                 {'North': north, 'South': south})
                self.assertEqual(grouped['overall'], {name: overall})
                self.assertEqual(grouped['warnings'], [])

    def test_row_count_and_count_column_differ_when_values_are_missing(self):
        df = pd.DataFrame({'a': [1.5, None, 3.0]})
        result = self.run_query(df, [metric('count'), metric('count', 'a')])
        self.assertEqual(result['rows'], [{'count': 3, 'count_a': 2}])
        self.assertWarns_(result, '1 of 3', 'a')

    def test_min_and_max_of_dates(self):
        result = self.run_query(self.df, [metric('min', 'when'), metric('max', 'when')])
        self.assertEqual(result['rows'], [{'min_when': '2025-01-01', 'max_when': '2025-03-09'}])

    def test_min_and_max_keep_the_time_when_present(self):
        df = pd.DataFrame({'at': pd.to_datetime(['2025-01-01 08:30', '2025-01-02 00:00'])})
        self.assertEqual(self.run_query(df, [metric('min', 'at')])['rows'], [{'min_at': '2025-01-01T08:30:00'}])

    def test_distinct_count_and_count_on_text(self):
        result = self.run_query(self.df, [metric('distinct_count', 'region'), metric('count', 'region')])
        self.assertEqual(result['rows'], [{'distinct_count_region': 2, 'count_region': 5}])

    def test_large_integer_sum_does_not_wrap(self):
        df = pd.DataFrame({'n': [2 ** 62, 2 ** 62, 2 ** 62]})
        self.assertEqual(self.run_query(df, [metric('sum', 'n')])['overall']['sum_n'], float(3 * 2 ** 62))


class FilterTests(QueryTestCase):
    def setUp(self):
        self.df = pd.DataFrame({
            'id': [1, 2, 3, 4, 5],
            'name': ['a.b', 'axb', 'C+', None, 'a.b'],
            'n': [10.0, 20.0, 30.0, 40.0, None],
            'flag': [True, False, True, None, False],
            'at': ['2025-01-01 00:00', '2025-01-01 23:59', '2025-01-02 00:00', '2025-01-03 12:00', None],
        })

    def matched(self, *filters):
        result = self.run_query(self.df, [metric('count')], [{'column': 'id'}], filters=list(filters))
        return sorted(row['id'] for row in result['rows'])

    def test_every_operator(self):
        cases = [
            (where('n', 'eq', 20), [2]), (where('n', 'ne', 20), [1, 3, 4]),
            (where('n', 'gt', 20), [3, 4]), (where('n', 'gte', 20), [2, 3, 4]),
            (where('n', 'lt', 20), [1]), (where('n', 'lte', 20), [1, 2]),
            (where('n', 'in', [10, 40]), [1, 4]),
            (where('n', 'is_missing'), [5]), (where('n', 'not_missing'), [1, 2, 3, 4]),
            (where('name', 'eq', 'a.b'), [1, 5]), (where('name', 'ne', 'a.b'), [2, 3]),
            (where('name', 'in', ['axb', 'C+']), [2, 3]),
            (where('name', 'contains', 'a.b'), [1, 5]),  # A regex would also match "axb".
            (where('name', 'contains', '+'), [3]),       # A regex would be invalid.
            (where('name', 'is_missing'), [4]),
            (where('flag', 'eq', True), [1, 3]), (where('flag', 'ne', True), [2, 5]),
            (where('id', 'gte', 4), [4, 5]),
        ]
        for item, expected in cases:
            with self.subTest(filter=item):
                self.assertEqual(self.matched(item), expected)

    def test_date_operators_treat_a_plain_date_as_the_whole_day(self):
        cases = [
            (where('at', 'eq', '2025-01-01'), [1, 2]), (where('at', 'ne', '2025-01-01'), [3, 4]),
            (where('at', 'gt', '2025-01-01'), [3, 4]), (where('at', 'gte', '2025-01-02'), [3, 4]),
            (where('at', 'lt', '2025-01-02'), [1, 2]), (where('at', 'lte', '2025-01-01'), [1, 2]),
            (where('at', 'in', ['2025-01-02', '2025-01-03']), [3, 4]),
            (where('at', 'eq', date(2025, 1, 3)), [4]),
            (where('at', 'eq', '2025-01-01 23:59'), [2]), (where('at', 'gt', '2025-01-01 00:00'), [2, 3, 4]),
            (where('at', 'lte', '2025-01-01 00:00'), [1]), (where('at', 'eq', '1 January 2025'), [1, 2]),
            (where('at', 'is_missing'), [5]),
        ]
        for item, expected in cases:
            with self.subTest(filter=item):
                self.assertEqual(self.matched(item), expected)

    def test_filters_combine_with_and(self):
        self.assertEqual(self.matched(where('n', 'gte', 20), where('flag', 'eq', True)), [3])

    def test_ne_reports_missing_rows_it_leaves_out(self):
        result = self.run_query(self.df, [metric('count')], filters=[where('n', 'ne', 20)])
        self.assertWarns_(result, '1 row', 'n', 'ne')

    def test_zero_matched_rows(self):
        filters = [where('n', 'gt', 1000)]
        single = self.run_query(self.df, [metric('count'), metric('sum', 'n'), metric('max', 'at')], filters=filters)
        self.assertEqual(single['rows'], [{'count': 0, 'sum_n': None, 'max_at': None}])
        self.assertEqual((single['rows_total'], single['rows_matched']), (5, 0))
        self.assertWarns_(single, 'No rows matched')
        for group in ([{'column': 'name'}], [{'column': 'at', 'date_part': 'week'}, {'column': 'flag'}]):
            for sort in (None, {'by': 'count', 'direction': 'asc'}):
                grouped = self.run_query(self.df, [metric('count'), metric('sum', 'n')], group, filters, sort)
                self.assertEqual((grouped['rows'], grouped['total_groups'], grouped['truncated']), ([], 0, False))
                self.assertEqual(grouped['overall'], {'count': 0, 'sum_n': None})

    def test_empty_dataset(self):
        df = pd.DataFrame({'n': pd.Series(dtype=float)})
        self.assertEqual(self.run_query(df, [metric('sum', 'n')])['rows'], [{'sum_n': None}])

    def test_very_large_filter_number(self):
        df = pd.DataFrame({'n': [1, 2]})
        self.assertEqual(self.run_query(df, [metric('count')], filters=[where('n', 'lt', 10 ** 30)])['rows_matched'], 2)


class GroupingTests(QueryTestCase):
    def test_two_column_grouping_returns_only_existing_pairs(self):
        df = pd.DataFrame({'r': ['N', 'N', 'S', 'N'], 'p': ['x', 'y', 'x', 'x'], 'v': [1, 2, 4, 8]})
        result = self.run_query(df, [metric('sum', 'v')], [{'column': 'r'}, {'column': 'p'}])
        self.assertEqual([(row['r'], row['p'], row['sum_v']) for row in result['rows']],
                         [('N', 'x', 9), ('S', 'x', 4), ('N', 'y', 2)])

    def test_month_grouping_keeps_years_apart_and_is_chronological(self):
        df = pd.DataFrame({'d': ['2025-03-31', '2024-03-01', '2025-01-15', '2025-03-01', '2024-12-31'],
                           'v': [1, 100, 10, 2, 5]})
        result = self.run_query(df, [metric('sum', 'v')], [{'column': 'd', 'date_part': 'month'}])
        self.assertEqual([(row['d_month'], row['sum_v']) for row in result['rows']],
                         [('2024-03', 100), ('2024-12', 5), ('2025-01', 10), ('2025-03', 3)])

    def test_every_date_part(self):
        df = pd.DataFrame({'d': pd.to_datetime(['2024-12-30 10:00', '2025-05-01 00:00'])})
        expected = {'year': [2024, 2025], 'quarter': ['2024-Q4', '2025-Q2'], 'month': ['2024-12', '2025-05'],
                    'week': ['2025-W01', '2025-W18'],  # ISO weeks: 30 Dec 2024 is in 2025 week 1.
                    'day': ['2024-12-30', '2025-05-01']}
        for part, labels in expected.items():
            with self.subTest(part=part):
                result = self.run_query(df, [metric('count')], [{'column': 'd', 'date_part': part}])
                self.assertEqual([row[f'd_{part}'] for row in result['rows']], labels)

    def test_date_part_sorts_chronologically_when_it_is_the_second_group(self):
        df = pd.DataFrame({'r': ['A', 'B', 'B'], 'd': ['2025-02-01', '2025-01-01', '2025-03-01']})
        result = self.run_query(df, [metric('count')], [{'column': 'r'}, {'column': 'd', 'date_part': 'month'}])
        self.assertEqual([row['d_month'] for row in result['rows']], ['2025-01', '2025-02', '2025-03'])

    def test_numeric_year_grouping(self):
        complete = pd.DataFrame({'Year': [2024, 2025, 2025], 'v': [5, 1, 2]})
        result = self.run_query(complete, [metric('sum', 'v')], [{'column': 'Year'}])
        self.assertEqual([(row['Year'], row['sum_v']) for row in result['rows']], [(2024, 5), (2025, 3)])
        gaps = pd.DataFrame({'Year': [2024, None, 2025], 'v': [5, 1, 2]})
        labels = [row['Year'] for row in self.run_query(gaps, [metric('sum', 'v')], [{'column': 'Year'}])['rows']]
        self.assertEqual(json.dumps(labels), '[2024, 2025, "(missing)"]')

    def test_boolean_grouping(self):
        for flags in ([True, False, True], [True, False, None]):
            df = pd.DataFrame({'flag': flags, 'v': [1, 2, 4]})
            rows = self.run_query(df, [metric('sum', 'v')], [{'column': 'flag'}])['rows']
            self.assertEqual({row['flag']: row['sum_v'] for row in rows},
                             {True: 5, False: 2} if flags[2] else {True: 1, False: 2, '(missing)': 4})

    def test_missing_group_is_not_merged_with_real_text(self):
        df = pd.DataFrame({'g': ['(missing)', None, 'a', None], 'v': [1, 2, 4, 8]})
        result = self.run_query(df, [metric('sum', 'v')], [{'column': 'g'}])
        self.assertEqual({row['g']: row['sum_v'] for row in result['rows']},
                         {'(missing)': 1, '(missing 2)': 10, 'a': 4})
        self.assertWarns_(result, '(missing 2)')

    def test_output_names_stay_unique(self):
        df = pd.DataFrame({'count': ['a', 'b', 'a']})
        result = self.run_query(df, [metric('count')], [{'column': 'count'}])
        self.assertEqual(result['columns'], ['count', 'count_2', 'count_2_percent'])
        self.assertEqual(result['rows'][0]['count_2'], 2)


class DateSummaryTests(QueryTestCase):
    MONTH = [{'column': 'd', 'date_part': 'month'}]

    def summary(self, rows, metrics=None, group_by=None, **kwargs):
        df = pd.DataFrame(rows, columns=['d', 'shop', 'v'])
        return self.run_query(df, metrics or [metric('sum', 'v')], group_by or self.MONTH, **kwargs)['date_summary']

    def test_first_last_highest_and_lowest(self):
        rows = [('2025-02-01', 'a', 7), ('2024-12-01', 'a', 5), ('2025-01-03', 'a', 9), ('2025-01-09', 'a', 1), ('2025-03-01', 'a', 2)]
        self.assertEqual(self.summary(rows), {'groups_covered': 4, 'metrics': {'sum_v': {
            'first': {'group': '2024-12', 'value': 5}, 'last': {'group': '2025-03', 'value': 2},
            'highest': {'value': 10, 'groups': ['2025-01'], 'group_count': 1},
            'lowest': {'value': 2, 'groups': ['2025-03'], 'group_count': 1}}}})

    def test_truncated_and_sorted_results_still_cover_every_group(self):
        # 48 months valued 100-147, except a dip in October of the last year.
        months = pd.date_range('2011-01-01', periods=48, freq='MS')
        rows = [(day, 'a', 50 if str(day)[:7] == '2014-10' else 100 + i) for i, day in enumerate(months)]
        for sort in (None, {'by': 'sum_v', 'direction': 'desc'}):
            summary = self.summary(rows, limit=3, sort=sort)
            item = summary['metrics']['sum_v']
            self.assertEqual(summary['groups_covered'], 48)
            self.assertEqual((item['first']['group'], item['last']), ('2011-01', {'group': '2014-12', 'value': 147}))
            self.assertEqual((item['lowest']['groups'], item['lowest']['value']), (['2014-10'], 50))
            self.assertEqual(item['highest']['groups'], ['2014-12'])
        # A filtered query gives the true figures for part of the period.
        part = self.summary(rows, filters=[where('d', 'gte', '2014-08-01')])
        self.assertEqual((part['groups_covered'], part['metrics']['sum_v']['lowest']['value']), (5, 50))

    def test_ties_are_listed_up_to_five_and_counted(self):
        rows = [(f'2025-{month:02d}-01', 'a', 4) for month in range(1, 9)]
        item = self.summary(rows)['metrics']['sum_v']
        self.assertEqual(item['highest'], {'value': 4, 'groups': ['2025-01', '2025-02', '2025-03', '2025-04', '2025-05'], 'group_count': 8})
        self.assertEqual(item['lowest'], item['highest'])

    def test_null_values(self):
        rows = [('2025-01-01', 'a', None), ('2025-02-01', 'a', 3), ('2025-03-01', 'a', 8)]
        item = self.summary(rows)['metrics']['sum_v']
        self.assertEqual(item['first'], {'group': '2025-01', 'value': None})
        self.assertEqual((item['lowest']['value'], item['highest']['value'], item['empty_groups']), (3, 8, 1))
        empty = self.summary([(f'2025-0{month}-01', 'a', np.nan) for month in (1, 2, 3)], [metric('sum', 'v'), metric('count')])
        self.assertEqual((empty['metrics']['sum_v']['highest'], empty['metrics']['sum_v']['lowest']), (None, None))
        self.assertEqual(empty['metrics']['count']['highest']['value'], 1)

    def test_rows_without_a_date_are_not_a_period(self):
        rows = [('2025-01-01', 'a', 1), ('2025-02-01', 'a', 2), ('2025-02-03', 'a', 3), ('2025-02-04', 'a', 1), (None, 'a', 999)]
        summary = self.summary(rows)
        item = summary['metrics']['sum_v']
        self.assertEqual((summary['groups_covered'], summary['groups_without_date']), (2, 1))
        self.assertEqual((item['last']['group'], item['highest']['value']), ('2025-02', 6))
        only_missing = pd.DataFrame({'d': pd.to_datetime([None, None]), 'v': [1, 2]})
        self.assertNotIn('date_summary', self.run_query(only_missing, [metric('sum', 'v')], self.MONTH))

    def test_two_groups_give_only_highest_and_lowest(self):
        rows = [('2025-01-01', 'a', 1), ('2025-01-01', 'b', 5), ('2025-02-01', 'a', 3)]
        item = self.summary(rows, group_by=[{'column': 'shop'}, *self.MONTH])['metrics']['sum_v']
        self.assertEqual(item, {'highest': {'value': 5, 'groups': [['b', '2025-01']], 'group_count': 1},
                                'lowest': {'value': 1, 'groups': [['a', '2025-01']], 'group_count': 1}})

    def test_only_present_when_grouped_by_a_date_part(self):
        df = pd.DataFrame({'d': ['2025-01-01'] * 3, 'v': [1, 2, 3]})
        for group in (None, [{'column': 'd'}]):
            self.assertNotIn('date_summary', self.run_query(df, [metric('sum', 'v')], group))
        no_rows = self.run_query(df, [metric('sum', 'v')], self.MONTH, [where('v', 'gt', 9)])
        self.assertNotIn('date_summary', no_rows)


class SortLimitAndPercentTests(QueryTestCase):
    def setUp(self):
        self.df = pd.DataFrame({'p': ['d', 'c', 'b', 'a', 'a'], 'v': [50, 20, 20, 4, 6]})

    def test_top_n_truncation_overall_and_percent(self):
        result = self.run_query(self.df, [metric('sum', 'v')], [{'column': 'p'}], limit=2)
        self.assertEqual(result['rows'], [{'p': 'd', 'sum_v': 50, 'sum_v_percent': 50.0},
                                          {'p': 'b', 'sum_v': 20, 'sum_v_percent': 20.0}])
        self.assertEqual((result['total_groups'], result['returned_groups'], result['truncated']), (4, 2, True))
        self.assertEqual(result['overall'], {'sum_v': 100})
        self.assertWarns_(result, '2 of 4')

    def test_ties_are_stable_whatever_the_row_order(self):
        for frame in (self.df, self.df.iloc[::-1]):
            for direction, expected in (('desc', 'dbca'), ('asc', 'abcd')):
                rows = self.run_query(frame, [metric('sum', 'v')], [{'column': 'p'}],
                                      sort={'by': 'sum_v', 'direction': direction})['rows']
                self.assertEqual(''.join(row['p'] for row in rows), expected)

    def test_sort_by_group_keeps_missing_last_both_ways(self):
        df = pd.DataFrame({'g': ['a', None, 'b']})
        for direction, expected in (('asc', ['a', 'b', '(missing)']), ('desc', ['b', 'a', '(missing)'])):
            rows = self.run_query(df, [metric('count')], [{'column': 'g'}],
                                  sort={'by': 'g', 'direction': direction})['rows']
            self.assertEqual([row['g'] for row in rows], expected)

    def test_sort_by_second_metric_and_percent(self):
        for by in ('count', 'count_percent'):
            rows = self.run_query(self.df, [metric('sum', 'v'), metric('count')], [{'column': 'p'}],
                                  sort={'by': by, 'direction': 'desc'}, limit=1)['rows']
            self.assertEqual((rows[0]['p'], rows[0]['count'], rows[0]['count_percent']), ('a', 2, 40.0))

    def test_overall_average_is_over_rows_not_groups(self):
        result = self.run_query(pd.DataFrame({'g': ['a', 'a', 'a', 'b'], 'v': [0, 0, 0, 8]}),
                                [metric('average', 'v')], [{'column': 'g'}], limit=1)
        self.assertEqual(result['overall'], {'average_v': 2})
        self.assertNotIn('average_v_percent', result['columns'])

    def test_percent_is_null_for_zero_total_and_mixed_signs(self):
        for values, reason in (([0, 0], 'zero'), ([30, -10], 'positive and negative'), ([5, -5], 'positive and negative')):
            with self.subTest(values=values):
                result = self.run_query(pd.DataFrame({'g': ['a', 'b'], 'v': values}),
                                        [metric('sum', 'v')], [{'column': 'g'}])
                self.assertEqual([row['sum_v_percent'] for row in result['rows']], [None, None])
                self.assertWarns_(result, 'Percentages for sum_v', reason)

    def test_no_rows_are_dropped_from_a_large_dataset(self):
        # 6,000 rows over 40 products: product i has 150 rows of value i + 1.
        df = pd.DataFrame({'product': [f'P{i % 40:02d}' for i in range(6000)],
                           'v': [i % 40 + 1 for i in range(6000)]})
        result = self.run_query(df, [metric('sum', 'v'), metric('count')], [{'column': 'product'}], limit=100)
        self.assertEqual((result['rows_matched'], result['total_groups'], result['truncated']), (6000, 40, False))
        self.assertEqual({row['product']: row['sum_v'] for row in result['rows']},
                         {f'P{i:02d}': 150 * (i + 1) for i in range(40)})
        self.assertEqual(result['overall'], {'sum_v': 150 * 820, 'count': 6000})
        self.assertAlmostEqual(sum(row['sum_v_percent'] for row in result['rows']), 100)
        top = self.run_query(df, [metric('sum', 'v')], [{'column': 'product'}], limit=5)
        self.assertEqual([row['product'] for row in top['rows']], ['P39', 'P38', 'P37', 'P36', 'P35'])
        self.assertEqual(top['overall'], {'sum_v': 123000})


class DataProblemTests(QueryTestCase):
    def test_sum_of_only_missing_values_is_null(self):
        df = pd.DataFrame({'g': ['a', 'a', 'b'], 'v': [None, None, 3.0]})
        result = self.run_query(df, [metric('sum', 'v')], [{'column': 'g'}])
        self.assertEqual(result['rows'], [{'g': 'b', 'sum_v': 3.0, 'sum_v_percent': 100.0},
                                          {'g': 'a', 'sum_v': None, 'sum_v_percent': None}])
        self.assertWarns_(result, '2 of 3', 'v')

    def test_infinity_is_treated_as_missing(self):
        df = pd.DataFrame({'v': [1.0, np.inf, -np.inf, 3.0]})
        result = self.run_query(df, [metric('sum', 'v'), metric('max', 'v'), metric('count', 'v')])
        self.assertEqual(result['rows'], [{'sum_v': 4.0, 'max_v': 3.0, 'count_v': 2}])
        self.assertWarns_(result, '2 infinite', 'v')
        missing = self.run_query(df, [metric('count')], filters=[where('v', 'is_missing')])
        self.assertEqual(missing['rows_matched'], 2)

    def test_unreadable_dates_are_counted_and_grouped_as_missing(self):
        df = pd.DataFrame({'d': ['2025-01-01'] * 9 + ['unknown']})
        result = self.run_query(df, [metric('count')], [{'column': 'd', 'date_part': 'month'}])
        self.assertEqual([(row['d_month'], row['count']) for row in result['rows']], [('2025-01', 9), ('(missing)', 1)])
        self.assertWarns_(result, '1 value', 'could not be read as dates')

    def test_ambiguous_dates_warn_with_the_interpretation_used(self):
        df = pd.DataFrame({'d': ['03/04/2025', '05/05/2025', '04/30/2025']})
        result = self.run_query(df, [metric('count')], [{'column': 'd', 'date_part': 'month'}])
        self.assertEqual([row['d_month'] for row in result['rows']], ['2025-03', '2025-04', '2025-05'])
        self.assertWarns_(result, '1 date value', 'month/day', '"03/04/2025" was read as 2025-03-04')
        self.assertFalse(any('inconsistent' in text for text in result['warnings']))

    def test_mixed_day_and_month_order_gets_a_stronger_warning(self):
        df = pd.DataFrame({'d': ['03/04/2025', '25/12/2025', '2025-01-01']})
        result = self.run_query(df, [metric('max', 'd')])
        self.assertEqual(result['overall'], {'max_d': '2025-12-25'})
        self.assertWarns_(result, '25/12/2025', 'inconsistent')

    def test_unambiguous_dates_do_not_warn(self):
        df = pd.DataFrame({'d': ['2025-03-04', '2025-04-03', '2025-04-05']})
        self.assertEqual(self.run_query(df, [metric('max', 'd')])['warnings'], [])

    def test_ambiguous_filter_date_warns(self):
        df = pd.DataFrame({'d': pd.to_datetime(['2025-03-04', '2025-04-03'])})
        result = self.run_query(df, [metric('min', 'd')], filters=[where('d', 'eq', '03/04/2025')])
        self.assertEqual(result['rows'], [{'min_d': '2025-03-04'}])
        self.assertWarns_(result, 'the filter on d', 'month/day')

    def test_timezone_aware_dates(self):
        df = pd.DataFrame({'d': pd.to_datetime(['2025-01-01 23:30', '2025-01-02 01:00']).tz_localize('Asia/Singapore')})
        result = self.run_query(df, [metric('count')], filters=[where('d', 'eq', '2025-01-01')])
        self.assertEqual(result['rows_matched'], 1)
        exact = self.run_query(df, [metric('count')], filters=[where('d', 'eq', '2025-01-01T15:30:00Z')])
        self.assertEqual(exact['rows_matched'], 1)


class ValidationTests(QueryTestCase):
    def setUp(self):
        self.df = pd.DataFrame({'Region': ['N', 'S', 'N'], 'Sales': [1, 2, 3], 'customer_id': [7, 8, 9],
                                'flag': [True, False, True], 'd': ['2025-01-01', '2025-01-02', '2025-01-03']})

    def test_invalid_requests_have_clear_messages(self):
        count, by_region = [metric('count')], [{'column': 'Region'}]
        cases = [
            (dict(metrics=[metric('sum', 'sale')]), 'Did you mean: Sales'),
            (dict(metrics=[metric('sum', 'zzzzzz')]), 'not found'),
            (dict(metrics=[metric('sum', 5)]), 'must be text'),
            (dict(metrics=[]), '1 to 5'), (dict(metrics=None), '1 to 5'), (dict(metrics=count * 6), '1 to 5'),
            (dict(metrics='count'), 'list'), (dict(metrics=['count']), 'object'),
            (dict(metrics=count * 2), 'only once'),
            (dict(metrics=[{'column': 'Sales'}]), 'function'),
            (dict(metrics=[metric('eval', 'Sales')]), 'Unsupported metric function'),
            (dict(metrics=[metric('sum')]), 'needs a column'),
            (dict(metrics=[{**metric('sum', 'Sales'), 'extra': 1}]), 'Unknown metric setting'),
            (dict(metrics=[metric('sum', 'Region')]), 'numerical'),
            (dict(metrics=[metric('average', 'customer_id')]), 'identifier'),
            (dict(metrics=[metric('median', 'd')]), 'numerical'),
            (dict(metrics=[metric('sum', 'flag')]), 'numerical'),
            (dict(metrics=[metric('max', 'Region')]), 'numerical or date'),
            (dict(metrics=count, group_by=by_region * 3), '0 to 2'),
            (dict(metrics=count, group_by=by_region * 2), 'only once'),
            (dict(metrics=count, group_by=[{'column': 'Region', 'date_part': 'month'}]), 'date column'),
            (dict(metrics=count, group_by=[{'column': 'd', 'date_part': 'hour'}]), 'date part'),
            (dict(metrics=count, filters=[where('Sales', 'eq', 1)] * 11), '0 to 10'),
            (dict(metrics=count, filters=[where('Sales', 'like', 1)]), 'filter operator'),
            (dict(metrics=count, filters=[where('Sales', 'eq')]), 'needs a value'),
            (dict(metrics=count, filters=[where('Sales', 'eq', '1')]), 'needs a number'),
            (dict(metrics=count, filters=[where('Sales', 'eq', True)]), 'needs a number'),
            (dict(metrics=count, filters=[where('Sales', 'gt', float('nan'))]), 'needs a number'),
            (dict(metrics=count, filters=[where('Sales', 'gt', 10 ** 400)]), 'needs a number'),
            (dict(metrics=count, filters=[where('Sales', 'in', 1)]), 'list'),
            (dict(metrics=count, filters=[where('Sales', 'in', [])]), 'list'),
            (dict(metrics=count, filters=[where('Sales', 'contains', '1')]), 'text column'),
            (dict(metrics=count, filters=[where('Sales', 'is_missing', False)]), 'does not take a value'),
            (dict(metrics=count, filters=[where('Region', 'eq', 1)]), 'needs text'),
            (dict(metrics=count, filters=[where('Region', 'gt', 'A')]), 'numerical or date'),
            (dict(metrics=count, filters=[where('flag', 'eq', 'yes')]), 'true or false'),
            (dict(metrics=count, filters=[where('d', 'eq', 'soon')]), 'full date'),
            (dict(metrics=count, filters=[where('d', 'lte', '2025-03')]), 'full date'),
            (dict(metrics=count, filters=[where('d', 'lte', 'March 2025')]), 'full date'),
            (dict(metrics=count, filters=[where('d', 'eq', '2025-02-30')]), 'full date'),
            (dict(metrics=count, filters=[where('d', 'eq', 2025)]), 'full date'),
            (dict(metrics=count, filters=[where('d', 'eq', '2025-01-01T00:00Z')]), 'timezone'),
            (dict(metrics=count, sort={'by': 'Sales', 'direction': 'asc'}), 'sort column'),
            (dict(metrics=count, sort={'by': 'count', 'direction': 'up'}), 'sort direction'),
            (dict(metrics=count, sort='count'), 'object'),
        ]
        cases += [(dict(metrics=count, limit=limit), 'limit') for limit in (0, 101, -1, 2.5, '5', True)]
        for kwargs, message in cases:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message):
                aggregate(self.df, **kwargs)

    def test_column_names_and_values_are_never_evaluated(self):
        name = '__import__("os").getcwd()'
        df = pd.DataFrame({name: ['@x', '`y`', '@x']})
        result = self.run_query(df, [metric('count')], [{'column': name}], [where(name, 'eq', '@x')])
        self.assertEqual((result['rows'][0][name], result['rows'][0]['count']), ('@x', 2))


if __name__ == '__main__':
    unittest.main()
