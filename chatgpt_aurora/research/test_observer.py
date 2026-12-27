import unittest
from unittest.mock import patch
import observer
from test_forward import obs
class ObserverTests(unittest.TestCase):
    def test_terminal_no_requests(self):
        with patch("observer.forward.collect") as collect:
            observer.run(lambda:True)
            collect.assert_not_called()
    def test_collect_one(self):
        emit=[]
        with patch("observer.forward.collect",return_value=obs()),patch("observer.time.sleep"):
            observer.run(lambda:bool(emit),lambda *a,**kw:emit.append(a[0]))
        self.assertEqual(len(emit),1)
        self.assertTrue(emit[0].startswith("AURORA_RESEARCH_OBS "))
    def test_error_no_raise(self):
        emit=[]
        with patch("observer.forward.collect",side_effect=RuntimeError("offline")),patch("observer.time.sleep"):
            observer.run(lambda:bool(emit),lambda *a,**kw:emit.append(a[0]))
        self.assertTrue(emit[0].startswith("AURORA_RESEARCH_ERROR "))
if __name__=="__main__": unittest.main()
