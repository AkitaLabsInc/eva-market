import json
import time
import pytest


def test_boolean_distinct(env):
    p = env.root / 'b.json'
    p.write_text('[{"b":true},{"b":false}]')
    assert env.profile(p)['fields'][0]['distinct'] == 2


@pytest.mark.parametrize('fmt,text', [('json', '[{"x":"' + '界'*40 + '"}]'), ('csv', 'x\n"' + '界'*15 + '\n' + '界'*15 + '"\n')])
def test_unicode_record_bytes(env, fmt, text):
    p = env.root / ('x.' + fmt)
    p.write_text(text)
    assert env.err(env.profile, p, _s=env.settings(max_line_bytes=60)).code == 'record_too_large'


def test_reject_before_decode(env, monkeypatch):
    p = env.root / 'big.json'
    p.write_text('[{"x":[' + ','.join(['1']*1000) + ']}]')
    def forbidden(*a):
        pytest.fail('decoder allocated oversized element')
    monkeypatch.setattr(env.L.scan, '_decoder', lambda: type('Decoder', (), {'raw_decode': forbidden})())
    assert env.err(env.profile, p, _s=env.settings(max_line_bytes=100)).code == 'record_too_large'


@pytest.mark.parametrize('direction,expected', [('asc', ['1','2',None]), ('desc', ['2','1',None])])
def test_explicit_group_null_last(env, direction, expected):
    p = env.root / 'g.json'
    p.write_text('[{"g":null},{"g":2},{"g":1}]')
    r = env.query(p, group_by=['g'], aggregates=[{'fn':'count'}], order_by=[{'by':'g','dir':direction}])
    assert [g['key'][0] for g in r['groups']] == expected
    r = env.query(p, group_by=['g'], aggregates=[{'fn':'count'}], order_by=[{'by':'g','dir':direction}], offset=1, limit=1)
    assert r['groups'][0]['key'][0] == expected[1]


def test_complete_profile_bounds(env):
    p = env.root / 'wide.json'
    p.write_text(json.dumps([{('界'*120+str(i)):i for i in range(256)}]))
    r = env.profile(p)
    assert len(env.L.core.dumps(r)) <= 20000
    assert r['schema_complete'] is False
    assert 'omitted_field_names' not in r


def test_output_floor(L):
    limits, warnings = L.core.build_limits({'max_output_chars':1})
    assert limits.max_output_chars >= 1024 and warnings


def test_expired_before_first_record(env):
    records = env.L.scan.Records(b'[{"x":1}]', 'json', env.settings().limits, time.monotonic()-1)
    with pytest.raises(env.L.core.LensError, match='time budget'):
        list(records)


def test_acquisition_deadline(env, monkeypatch):
    p = env.root / 'd.csv'
    p.write_text('x\n1\n')
    with pytest.raises(env.L.core.LensError, match='time budget'):
        env.L.source.load_source(str(p), env.settings(), time.monotonic()-1)


@pytest.mark.parametrize('text', ['[{"x":"escaped \\\" } [ brace"}]', '[{"x":{"a":[1,2]}}]'])
def test_scanner_valid(env, text):
    p = env.root / 'ok.json'
    p.write_text(text)
    assert env.profile(p)['record_count'] == 1


@pytest.mark.parametrize('text', ['[{},]', '[{}, {bad}, {}]', '[{"x":1,"x":2}]', '[{"x":[1,2}]]'])
def test_scanner_invalid(env, text):
    p = env.root / 'bad.json'
    p.write_text(text)
    assert env.err(env.profile,p).code == 'invalid_json'


def test_file_only_model_definitions(plugin_module):
    plugin = plugin_module.plugin
    assert {t.name for t in plugin.tools} == {'data_lens_profile', 'data_lens_query'}
    assert {t.toolset for t in plugin.tools} == {'file'}
    declarations = plugin.declarations()
    assert declarations['provides_tools'] == ['data_lens_profile', 'data_lens_query']
    assert declarations['provides_middleware'] == ['tool_execution']


def test_middleware_complete_bound(env):
    from hermes_sdk.middleware import Return
    from hermes_sdk.testing import TestHost

    p = env.root / 'wide.json'
    p.write_text(json.dumps([{('界'*120+str(i)):i for i in range(256)}]))
    base = json.dumps({'content':'head', 'file_size':p.stat().st_size, 'truncated':True})
    svc = env.services()
    with TestHost(env.L.pkg.plugin, services=svc, plugin_id='data-lens') as host:
        result, calls, forwarded = env.call_middleware(svc.to_services(), args={'path': str(p)}, base=base)
        assert isinstance(result, Return) and len(result.value) <= 20000
        r = json.loads(result.value)
        assert r['data_lens_map'] and r['data_lens']['schema_complete'] is False


def test_scan_deadline_during_element(env, monkeypatch):
    calls = iter([0,0,0,10,10,10])
    monkeypatch.setattr(env.L.core.time, 'monotonic', lambda: next(calls,10))
    recs = env.L.scan.Records(('[{"x":"'+'a'*2000+'"}]').encode(), 'json', env.settings().limits, 5)
    with pytest.raises(env.L.core.LensError, match='time budget'):
        list(recs)


def test_acquisition_expiry_after_read(env, monkeypatch):
    p = env.root / 'd.csv'
    p.write_text('x\n1\n')
    clock = [0]
    real = env.L.source.os.read
    def read(fd,n):
        result = real(fd,n)
        clock[0] = 10
        return result
    monkeypatch.setattr(env.L.core.time, 'monotonic', lambda:clock[0])
    monkeypatch.setattr(env.L.source.os,'read',read)
    with pytest.raises(env.L.core.LensError, match='time budget'):
        env.L.source.load_source(str(p), env.settings(),5)


def test_nesting_before_decode(env, monkeypatch):
    p = env.root / 'deep.json'
    p.write_text('[{"x":'+ '['*40+'0'+']'*40+'}]')
    def forbidden(*a):
        pytest.fail('decoded over-depth element')
    monkeypatch.setattr(env.L.scan, '_decoder', lambda:type('Decoder',(),{'raw_decode':forbidden})())
    assert env.err(env.profile,p).code == 'nesting_too_deep'


def test_distinct_hash_collision_and_scale(env, monkeypatch):
    monkeypatch.setattr(env.L.profile, 'hash', lambda _:0, raising=False)
    p = env.root / 'distinct.json'
    p.write_text('[{"x":1.0},{"x":1.00},{"x":true},{"x":false},{"x":"1.0"}]')
    assert env.profile(p)['fields'][0]['distinct'] == 5


def test_default_megabyte_element_rejected_before_decode(env, monkeypatch):
    p = env.root / 'large.json'
    p.write_text('[{"x":[' + ','.join(['1']*600000) + ']}]')
    def forbidden(*a):
        pytest.fail('allocated pathological numeric array')
    monkeypatch.setattr(env.L.scan,'_decoder',lambda:type('Decoder',(),{'raw_decode':forbidden})())
    assert env.err(env.profile,p).code == 'record_too_large'


def test_error_envelope_at_minimum(env):
    from hermes_sdk import ToolError

    p = env.root / 'x.json'
    p.write_text('[{"x":1}]')
    with env.open_host(limits={'max_output_chars': 1024}) as (host, svc):
        response = host.call_tool('data_lens_profile', {'path': str(p)})
        assert isinstance(response, str) and len(response) <= 1024
        assert isinstance(json.loads(response), dict)
        failed = host.call_tool('data_lens_query', {'path': str(p), 'select': ['界' * 128]})
        assert isinstance(failed, ToolError)
        envelope = {'error': failed.message, **failed.details}
        assert len(json.dumps(envelope, ensure_ascii=False)) <= 1024
        assert isinstance(envelope, dict)


def test_explicit_order_ties_and_default_null_order(env):
    p = env.root / 'ties.json'
    p.write_text('[{"g":1,"h":"b"},{"g":null,"h":"a"},{"g":1,"h":"a"}]')
    default = env.query(p,group_by=['g','h'],aggregates=[{'fn':'count'}])
    assert default['groups'][0]['key'][0] is None
    for direction in ('asc','desc'):
        r = env.query(p,group_by=['g','h'],aggregates=[{'fn':'count'}],order_by=[{'by':'g','dir':direction}])
        assert [g['key'] for g in r['groups']] == [['1','a'],['1','b'],[None,'a']]
