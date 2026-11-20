import unittest

import pandas as pd

from services.data_analyzer import chart_data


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
        self.assertEqual(chart['data'][0]['x'][-1], '(other)')
        self.assertEqual(chart['data'][0]['y'][-1], 3 * (35 + 34 + 33 + 32 + 31 + 30))

    def test_grouped_scatter_returns_one_trace_per_group(self):
        chart = chart_data(self.frame, 'scatter', 'sales', 'units', group_by='segment')
        self.assertEqual({trace['name'] for trace in chart['data']}, {'East', 'West'})
        self.assertTrue(all(trace['type'] == 'scatter' for trace in chart['data']))


if __name__ == '__main__':
    unittest.main()
