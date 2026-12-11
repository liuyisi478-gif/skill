"""Exact arithmetic and equivalent scalar quantities. No arbitrary Python evaluation."""

import argparse
import ast
from fractions import Fraction
import operator
import re

TRANSLATION = str.maketrans("０１２３４５６７８９＋－−×÷（）．", "0123456789+--*/().")
OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub,
             ast.Mult: operator.mul, ast.Div: operator.truediv}
NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
UNITS = {
    "毫米": ("长度", Fraction(1, 1000)), "厘米": ("长度", Fraction(1, 100)),
    "分米": ("长度", Fraction(1, 10)), "米": ("长度", Fraction(1)), "千米": ("长度", Fraction(1000)),
    "平方厘米": ("面积", Fraction(1, 10000)), "平方分米": ("面积", Fraction(1, 100)),
    "平方米": ("面积", Fraction(1)), "平方千米": ("面积", Fraction(1000000)),
    "立方厘米": ("体积", Fraction(1, 1000000)), "立方分米": ("体积", Fraction(1, 1000)),
    "立方米": ("体积", Fraction(1)), "毫升": ("体积", Fraction(1, 1000000)),
    "升": ("体积", Fraction(1, 1000)), "克": ("质量", Fraction(1, 1000)),
    "千克": ("质量", Fraction(1)), "吨": ("质量", Fraction(1000)),
    "秒": ("时间", Fraction(1)), "分": ("时间", Fraction(60)), "时": ("时间", Fraction(3600)),
    "m": ("长度", Fraction(1)), "cm": ("长度", Fraction(1, 100)), "km": ("长度", Fraction(1000)),
    "m²": ("面积", Fraction(1)), "cm²": ("面积", Fraction(1, 10000)),
    "m³": ("体积", Fraction(1)), "cm³": ("体积", Fraction(1, 1000000)),
    "kg": ("质量", Fraction(1)), "g": ("质量", Fraction(1, 1000)),
}


def exact(expression):
    if len(expression) > 500:
        raise ValueError("算式过长，请拆成原解析中的单独步骤")
    expression = expression.translate(TRANSLATION).replace("％", "%").replace("^", "**").strip()
    expression = re.sub(rf"({NUMBER})\s*%", r"(\1/100)", expression)
    tree = ast.parse(expression, mode="eval")

    def value(node):
        if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
            source = ast.get_source_segment(expression, node)
            if source and re.fullmatch(NUMBER, source):
                return Fraction(source)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            operand = value(node.operand)
            return -operand if isinstance(node.op, ast.USub) else operand
        if isinstance(node, ast.BinOp):
            left, right = value(node.left), value(node.right)
            rule = OPERATORS.get(type(node.op))
            if rule:
                result = rule(left, right)
            elif isinstance(node.op, ast.Pow) and right.denominator == 1 and abs(right) <= 100:
                result = left ** int(right)
            else:
                raise ValueError("仅支持四则运算、括号、百分数和有限整数指数")
            if max(result.numerator.bit_length(), result.denominator.bit_length()) > 12000:
                raise ValueError("中间数值过大，请按题意拆分验证")
            return result
        raise ValueError("不支持该表达式，请核对原稿后分步验证")

    return value(tree.body)


def equal(left, right, left_unit=None, right_unit=None):
    a, b = exact(left), exact(right)
    if left_unit is None and right_unit is None:
        return a == b
    if left_unit not in UNITS or right_unit not in UNITS:
        raise ValueError("两侧都须指定受支持的单位")
    kind_a, factor_a = UNITS[left_unit]
    kind_b, factor_b = UNITS[right_unit]
    return kind_a == kind_b and a * factor_a == b * factor_b


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    calc = sub.add_parser("exact")
    calc.add_argument("expression")
    comparison = sub.add_parser("equal")
    comparison.add_argument("left")
    comparison.add_argument("right")
    comparison.add_argument("--left-unit")
    comparison.add_argument("--right-unit")
    args = parser.parse_args()
    try:
        if args.command == "exact":
            print(exact(args.expression))
        else:
            print("equal" if equal(args.left, args.right, args.left_unit, args.right_unit) else "different")
    except (ValueError, ZeroDivisionError, SyntaxError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
