import unittest
from unittest.mock import patch

import pandas as pd

from io import BytesIO

from services.data_processor import _normalize_column_names, read_dataset, excel_sheet_names


class NormalizeColumnNamesTests(unittest.TestCase):
    def test_unique_headers_are_preserved(self):
        self.assertEqual(_normalize_column_names(['id', 'name', 'score']), ['id', 'name', 'score'])

    def test_repeated_headers_receive_incrementing_suffixes(self):
        self.assertEqual(_normalize_column_names(['a', 'a', 'a']), ['a', 'a_2', 'a_3'])

    def test_generated_suffix_does_not_collide_with_later_header(self):
        self.assertEqual(_normalize_column_names(['a', 'a', 'a_2']), ['a', 'a_2', 'a_2_2'])

    def test_later_duplicate_skips_an_existing_suffix_name(self):
        self.assertEqual(_normalize_column_names(['a', 'a_2', 'a']), ['a', 'a_2', 'a_3'])

    def test_blank_and_missing_headers_get_unique_fallback_names(self):
        self.assertEqual(
            _normalize_column_names(['', None, '   ', float('nan'), 'column_1']),
            ['column_1', 'column_2', 'column_3', 'column_4', 'column_1_2'],
        )

    def test_read_dataset_applies_normalized_names_and_preserves_data(self):
        frame = pd.DataFrame([[10, 20, 30]], columns=['a', 'a', 'a_2'])
        with patch('services.data_processor.pd.read_csv', return_value=frame):
            result = read_dataset('sample.csv', b'ignored')

        self.assertEqual(list(result.columns), ['a', 'a_2', 'a_2_2'])
        self.assertEqual(result.iloc[0].tolist(), [10, 20, 30])

    def test_excel_sheet_names_and_selected_sheet_are_independent(self):
        buffer = BytesIO()
        with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
            pd.DataFrame({'orders': [1, 2]}).to_excel(writer, sheet_name='Orders', index=False)
            pd.DataFrame({'returned': ['yes']}).to_excel(writer, sheet_name='Returns', index=False)

        content = buffer.getvalue()
        self.assertEqual(excel_sheet_names('book.xlsx', content), ['Orders', 'Returns'])
        orders = read_dataset('book.xlsx', content, 'Orders')
        returns = read_dataset('book.xlsx', content, 'Returns')
        self.assertEqual(list(orders.columns), ['orders'])
        self.assertEqual(orders['orders'].tolist(), [1, 2])
        self.assertEqual(list(returns.columns), ['returned'])
        self.assertEqual(returns['returned'].tolist(), ['yes'])


if __name__ == '__main__':
    unittest.main()
