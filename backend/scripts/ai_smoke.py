"""Live check of AI questions against DeepSeek, using a small synthetic dataset.

Needs DEEPSEEK_API_KEY in backend/.env and makes real, billed requests:
    backend\\.venv\\Scripts\\python.exe backend\\scripts\\ai_smoke.py
"""
from collections import defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import ai_client  # noqa: E402
from services.ai_chat import answer_question  # noqa: E402
from services.data_processor import read_dataset  # noqa: E402
from services.data_query import ColumnCache  # noqa: E402

# Electronics has the highest total, but Furniture has the highest average.
SALES = [
    ('2024-11-05', 'Phone', 'Electronics', 700), ('2024-11-18', 'Cable', 'Electronics', 20),
    ('2024-12-02', 'Desk', 'Furniture', 650), ('2024-12-20', 'Phone', 'Electronics', 720),
    ('2025-01-09', 'Chair', 'Furniture', 450), ('2025-01-15', 'Notebook', 'Stationery', 15),
    ('2025-01-28', 'Cable', 'Electronics', 25), ('2025-02-03', 'Phone', 'Electronics', 690),
    ('2025-02-14', 'Pen', 'Stationery', 8), ('2025-03-07', 'Desk', 'Furniture', 640),
    ('2025-03-19', 'Cable', 'Electronics', 30), ('2025-03-25', 'Notebook', 'Stationery', 18),
]


def build_entry():
    lines = ['order_date,product,category,sales'] + [','.join(map(str, row)) for row in SALES]
    frame = read_dataset('synthetic_sales.csv', '\n'.join(lines).encode())
    return {'frame': frame, 'filename': 'synthetic_sales.csv', 'selected_sheet': None,
            'column_cache': ColumnCache(frame)}


def expected_values():
    """Calculate the right answers without Pandas or the query layer."""
    products, months, categories = defaultdict(int), defaultdict(int), defaultdict(list)
    for day, product, category, sales in SALES:
        products[product] += sales
        months[day[:7]] += sales
        categories[category].append(sales)
    averages = {name: round(sum(values) / len(values), 2) for name, values in categories.items()}
    return {
        'top_products': sorted(products.items(), key=lambda item: -item[1])[:3],
        'months': sorted(months.items()),
        'category_averages': sorted(averages.items(), key=lambda item: -item[1]),
    }


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ai_client.load_environment()
    print('Status:', ai_client.status())
    entry, expected = build_entry(), expected_values()
    questions = [
        ('What are the top 3 products by total sales?', expected['top_products']),
        ('Show the monthly sales trend with a line chart.', expected['months']),
        ('哪个 category 的平均销售额最高？', expected['category_averages']),
        ('What will sales be next year?', 'The answer should say the data cannot establish this.'),
    ]
    failures = 0
    for number, (question, value) in enumerate(questions, 1):
        print(f'\n=== {number}. {question}')
        try:
            result = answer_question(entry, question)
        except ai_client.AIError as exc:
            failures += 1
            print(f'FAILED: {exc.code}: {exc.message}')
            continue
        print('Answer:  ', result['answer'])
        print('Expected:', value)
        for item in result['evidence']:
            print('Evidence:', json.dumps(item['arguments'], ensure_ascii=False))
            for row in item['result']['rows']:
                print('         ', json.dumps(row, ensure_ascii=False))
        for chart in result['charts']:
            print('Chart:   ', json.dumps(chart, ensure_ascii=False))
        print('Tools:   ', result['tools_used'])
        print('Warnings:', result['warnings'])
        print('Usage:   ', result['usage'])
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
