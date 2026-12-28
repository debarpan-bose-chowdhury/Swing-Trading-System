"""The book's realised lots equal the FIFO pieces the tax is worked out on (portfolio.api.fifo_pieces) on a golden run: one lot rule for both."""

from portfolio.api import fifo_pieces
from tests.backtest.helpers import Engine


class Pieces(Engine):
    def test_book_pieces_equal_tax_lots_on_the_golden_run(self):
        result, ledger = self.new()
        overlay = fifo_pieces(result.fills)
        mine = sorted((p.ticker, p.buy_day, p.sell_day, p.qty, p.pnl, p.long, p.buy_price, p.sell_price) for p in ledger.core.pieces)
        theirs = sorted(zip(overlay.ticker, overlay.buy_date, overlay.sell_date, overlay.qty, overlay.pnl, overlay["long"], overlay.buy_price,
                            overlay.sell_price, strict=True))
        self.assertGreater(len(mine), 5)
        self.assertEqual(mine, [tuple(x.item() if hasattr(x, "item") else x for x in row) for row in theirs])
