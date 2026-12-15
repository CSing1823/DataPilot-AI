import unittest

import pandas as pd

from services.data_analyzer import analyze, chart_data
from services.data_cleaner import quality
from services.data_profiler import profile


class BooleanColumnTests(unittest.TestCase):
    def check(self, values, missing):
        frame = pd.DataFrame({'active': values, 'units': [1, 2, 3, 5]})
        summary = profile(frame)
        self.assertEqual(summary['column_types'], {'active': 'categorical', 'units': 'numerical'})
        self.assertEqual(summary['missing_values'], missing)
        self.assertEqual(quality(frame)['columns'][0]['missing'], missing)
        result = analyze(frame)
        self.assertNotIn('active', result['numerical'])
        self.assertEqual(result['categorical']['active']['top'], 'True')
        self.assertEqual(result['categorical']['active']['unique'], 2)
        bar = chart_data(frame, 'bar', 'active', 'units', aggregation='sum')
        return dict(zip(bar['data'][0]['x'], bar['data'][0]['y']))

    def test_boolean_column_without_missing_values(self):
        self.assertEqual(self.check([True, False, True, True], 0), {'True': 9, 'False': 2})

    def test_boolean_column_with_missing_values(self):
        self.assertEqual(self.check([True, None, False, True], 1),
                         {'True': 6, '(missing)': 2, 'False': 3})


class ChartBuilderTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({
            'category': ['A', 'A', 'B', 'B'],
            'sales': [10, 15, 7, 3],
            'segment': ['East', 'West', 'East', 'East'],
            'units': [1, 2, 3, 4],
        })

    def test_bar_aggregates_numeric_measure_by_category(self):
        chart = chart_data(self.frame, 'bar', 'category', 'sales', aggregation='sum')
        self.assertEqual(chart['data'][0]['x'], ['A', 'B'])
        self.assertEqual(chart['data'][0]['y'], [25, 10])
        self.assertEqual(chart['layout']['yaxis']['title'], 'Sum sales')

    def test_bar_splits_aggregates_by_group(self):
        chart = chart_data(self.frame, 'bar', 'category', 'sales', aggregation='average', group_by='segment')
        east = next(trace for trace in chart['data'] if trace['name'] == 'East')
        west = next(trace for trace in chart['data'] if trace['name'] == 'West')
        self.assertEqual(east['y'], [10, 5])
        self.assertEqual(west['y'], [15, None])

    def test_bar_rejects_categorical_measure(self):
        with self.assertRaisesRegex(ValueError, 'numerical measurement'):
            chart_data(self.frame, 'bar', 'category', 'segment', aggregation='sum')

    def test_pie_generates_actual_pie_chart_from_counts(self):
        chart = chart_data(self.frame, 'pie', 'category')
        self.assertEqual(chart['data'][0]['type'], 'pie')
        self.assertEqual(chart['data'][0]['labels'], ['A', 'B'])
        self.assertEqual(chart['data'][0]['values'], [2, 2])

    def test_high_cardinality_bar_buckets_remaining_categories(self):
        frame = pd.DataFrame({'category': [f'Category {index}' for index in range(35)],
                              'sales': [index * 3 for index in range(1, 36)]})
        chart = chart_data(frame, 'bar', 'category', 'sales', aggregation='sum')
        self.assertEqual(len(chart['data'][0]['x']), 30)
        values = dict(zip(chart['data'][0]['x'], chart['data'][0]['y']))
        # The six lowest sellers are bucketed, not the last six listed.
        self.assertEqual(values['(other)'], 3 * (1 + 2 + 3 + 4 + 5 + 6))
        self.assertEqual(values['Category 34'], 3 * 35)

    def _rare_top_seller(self):
        # 35 common categories with two rows each (1 and 3), then one huge single-row sale.
        return pd.DataFrame({
            'category': [f'Common {index}' for index in range(35) for _ in range(2)] + ['Rare'],
            'sales': [1, 3] * 35 + [1000],
            'segment': ['East', 'West'] * 35 + ['East'],
        })

    def test_top_seller_with_few_rows_is_not_bucketed(self):
        for kind, labels, numbers in (('bar', 'x', 'y'), ('pie', 'labels', 'values')):
            with self.subTest(kind=kind):
                trace = chart_data(self._rare_top_seller(), kind, 'category', 'sales', aggregation='sum')['data'][0]
                values = dict(zip(trace[labels], trace[numbers]))
                self.assertEqual(len(values), 30)
                self.assertEqual(values['Rare'], 1000)
                self.assertEqual(values['(other)'], 7 * 4)

    def test_other_average_uses_underlying_rows(self):
        # Ranked by average: Top 0-28 stay. The rest hold [0, 0, 0] and [8].
        frame = pd.DataFrame({
            'category': [f'Top {index}' for index in range(29)] + ['Low'] * 3 + ['Mid'],
            'sales': [100] * 29 + [0, 0, 0, 8],
        })
        trace = chart_data(frame, 'bar', 'category', 'sales', aggregation='average')['data'][0]
        # 8 / 4 rows = 2, whereas averaging the two averages would give 4.
        self.assertEqual(dict(zip(trace['x'], trace['y']))['(other)'], 2)

    def test_grouped_limit_ranks_x_across_all_groups(self):
        chart = chart_data(self._rare_top_seller(), 'bar', 'category', 'sales',
                           aggregation='sum', group_by='segment')
        traces = {trace['name']: dict(zip(trace['x'], trace['y'])) for trace in chart['data']}
        self.assertEqual(traces['East']['Rare'], 1000)
        self.assertIsNone(traces['West']['Rare'])
        self.assertEqual(traces['East']['(other)'], 7 * 1)
        self.assertEqual(traces['West']['(other)'], 7 * 3)

    def test_count_limit_still_keeps_most_frequent_categories(self):
        trace = chart_data(self._rare_top_seller(), 'bar', 'category')['data'][0]
        values = dict(zip(trace['x'], trace['y']))
        self.assertNotIn('Rare', values)
        self.assertEqual(values['(other)'], 6 * 2 + 1)

    def test_grouped_scatter_returns_one_trace_per_group(self):
        chart = chart_data(self.frame, 'scatter', 'sales', 'units', group_by='segment')
        self.assertEqual({trace['name'] for trace in chart['data']}, {'East', 'West'})
        self.assertTrue(all(trace['type'] == 'scatter' for trace in chart['data']))


if __name__ == '__main__':
    unittest.main()
