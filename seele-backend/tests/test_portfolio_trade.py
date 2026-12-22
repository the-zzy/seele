import unittest
from datetime import date

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

from app import models, schemas
from app.database import Base
from app.routes.portfolio import create_trade, search_portfolio_stocks


def _trade(trade_date):
    return schemas.PortfolioTradeCreate(
        symbol='600000', name='测试股票', trade_type='BUY',
        trade_date=trade_date, price=10, quantity=100,
    )


class PortfolioTradeTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine, tables=[
            models.StockBasic.__table__,
            models.StockDaily.__table__,
            models.BoardInfo.__table__,
            models.BoardDaily.__table__,
            models.PortfolioTrade.__table__,
            models.PortfolioPosition.__table__,
            models.PortfolioClosed.__table__,
            models.PortfolioConfig.__table__,
            models.PortfolioDailyPosition.__table__,
            models.PortfolioDailySummary.__table__,
        ])
        self.session_factory = sessionmaker(bind=self.engine, autoflush=False)

    def tearDown(self):
        self.engine.dispose()

    def test_trade_is_committed_when_latest_daily_is_yesterday(self):
        with self.session_factory() as db:
            db.add(models.StockDaily(
                symbol='600000', trade_date=date(2026, 11, 17),
                high=11, low=9, close=10,
            ))
            db.commit()
            result = create_trade(_trade('2026-11-18'), db)
            self.assertEqual(result['code'], 200)
            self.assertEqual(result['data']['daily_data_warning'], ['600000@2026-11-18'])

        with self.session_factory() as db:
            self.assertEqual(db.query(func.count(models.PortfolioTrade.id)).scalar(), 1)
            self.assertEqual(db.query(models.PortfolioPosition).one().quantity, 100)
            self.assertEqual(db.query(func.count(models.PortfolioDailySummary.id)).scalar(), 0)

    def test_trade_rebuilds_daily_data_in_same_transaction(self):
        with self.session_factory() as db:
            db.add_all([
                models.StockDaily(symbol='600000', trade_date=date(2026, 11, 16),
                                  high=11, low=9, close=10),
                models.StockDaily(symbol='600000', trade_date=date(2026, 11, 17),
                                  high=12, low=10, close=11),
            ])
            db.commit()
            result = create_trade(_trade('2026-11-16'), db)
            self.assertEqual(result['code'], 200)
            self.assertNotIn('daily_data_warning', result['data'])

        with self.session_factory() as db:
            self.assertEqual(db.query(func.count(models.PortfolioTrade.id)).scalar(), 1)
            self.assertEqual(db.query(func.count(models.PortfolioDailyPosition.id)).scalar(), 2)
            self.assertEqual(db.query(func.count(models.PortfolioDailySummary.id)).scalar(), 2)

    def test_trade_is_saved_when_its_daily_close_is_missing(self):
        with self.session_factory() as db:
            db.add(models.StockDaily(
                symbol='000001', trade_date=date(2026, 11, 18), close=12,
            ))
            db.commit()
            result = create_trade(_trade('2026-11-18'), db)
            self.assertEqual(result['code'], 200)
            self.assertEqual(result['data']['daily_data_warning'], ['600000@2026-11-18'])

        with self.session_factory() as db:
            self.assertEqual(db.query(func.count(models.PortfolioTrade.id)).scalar(), 1)
            self.assertEqual(db.query(models.PortfolioPosition).one().quantity, 100)
            self.assertEqual(db.query(func.count(models.PortfolioDailySummary.id)).scalar(), 0)

    def test_search_includes_etfs_and_stocks(self):
        with self.session_factory() as db:
            db.add(models.StockBasic(symbol='600000', name='测试股票', industry='银行'))
            db.add(models.BoardInfo(code='510300', name='沪深300ETF', category='etf'))
            db.commit()
            etfs = search_portfolio_stocks('510300', 50, db)['data']
            stocks = search_portfolio_stocks('测试股票', 50, db)['data']
            self.assertEqual(etfs, [{'symbol': '510300', 'name': '沪深300ETF', 'industry': 'ETF'}])
            self.assertEqual(stocks, [{'symbol': '600000', 'name': '测试股票', 'industry': '银行'}])


if __name__ == '__main__':
    unittest.main()
