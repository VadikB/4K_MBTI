"""TEST publication must retain established target guards and exact repository route."""
import json
import sys
import pytest
from scripts import release_specialist_test as cli


def test_preview_is_offline_and_uses_whole_versioned_route(monkeypatch,capsys):
    monkeypatch.setitem(sys.modules,'Api.database',None)
    assert cli.main([])==0
    result=json.loads(capsys.readouterr().out)
    assert 'baseline_program' not in result
    assert result['applied'] is False and len(result['route'])==8
    assert result["program"] == "specialist_pilot@2.4"
    assert result["source_status"] == "WORKING" and result["CURRENT"] is False
    assert result['route'][5]=={'id':'CASE.SPEC.06','version':'v0.9'}
    assert result["route"][-1]["id"] == "CASE.SPEC.09"
    assert result['role']['checksum']=='c5c2234f9fdd237e14024ea6939e3bc5561fd27bf4fac416a52196dec79cbe8f'


@pytest.mark.parametrize('args',[['--publish'],['--publisher-user-id','7'],['--publish','--publisher-user-id','0'],['--pub']])
def test_explicit_apply_and_publisher_are_required(args):
    with pytest.raises(SystemExit) as exc:cli.main(args)
    assert exc.value.code==2


def test_wrong_checkout_fails_before_database(monkeypatch):
    monkeypatch.setitem(sys.modules,'Api.database',None)
    with pytest.raises(ValueError,match='CHECKOUT_REQUIRED'):
        cli.main(['--publish','--publisher-user-id','7'])
