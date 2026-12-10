"""Bambuddy keeps two inventories; only the one its Spoolman setting selects is live."""
import copy

import pytest

from printlab import bambuddy, core, material_intake, materials


SPOOLMAN_ROW = {'id': 6, 'material': 'PETG', 'subtype': 'Basic', 'color_name': 'Black', 'rgba': '000000FF',
                'label_weight': 1000, 'weight_used': 860, 'data_origin': 'spoolman', 'tag_uid': None,
                'tray_uuid': 'E3555B4EE99F4000000000000000000A'}
BUILTIN_ROW = {'id': 1, 'material': 'PETG', 'subtype': 'Basic', 'rgba': '000000FF',
               'label_weight': 1000, 'weight_used': 10, 'data_origin': 'rfid_auto'}


class Fake:
    """Answers only the paths of the selected inventory, so a wrong path fails loudly."""

    def __init__(self, enabled):
        self.status = {'enabled': enabled, 'connected': enabled, 'url': 'http://spoolman:8000' if enabled else None}
        self.gets, self.posts = [], []
        self.spoolman = [copy.deepcopy(SPOOLMAN_ROW)]
        self.builtin = [copy.deepcopy(BUILTIN_ROW)]

    def get(self, path):
        self.gets.append(path)
        if path == 'spoolman/status':
            return self.status
        if self.status['enabled'] is True:
            if path == 'spoolman/inventory/spools':
                return copy.deepcopy(self.spoolman)
            if path == 'spoolman/inventory/slot-assignments/all':
                return [{'printer_id': 1, 'printer_name': 'X2D', 'ams_id': 0, 'tray_id': 0,
                         'spoolman_spool_id': 6, 'ams_label': None}]
            if path.startswith('spoolman/inventory/spools/'):
                return copy.deepcopy(next(r for r in self.spoolman if path.endswith(f"/{r['id']}")))
        else:
            if path == 'inventory/spools':
                return copy.deepcopy(self.builtin)
            if path == 'inventory/assignments':
                return [{'printer_id': 1, 'ams_id': 0, 'tray_id': 0, 'spool_id': 1}]
        raise AssertionError(f'Unexpected path {path}')

    def post(self, path, json):
        self.posts.append((path, copy.deepcopy(json)))
        assert path == 'spoolman/inventory/spools'
        row = {'id': 100 + len(self.posts), **{k: v for k, v in json.items() if k != 'data_origin'},
               'data_origin': 'spoolman'}
        self.spoolman.append(row)
        return copy.deepcopy(row)

    def close(self):
        pass


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'ROOT', tmp_path)
    return tmp_path


def test_inventory_reads_spoolman_when_bambuddy_uses_spoolman(workspace, monkeypatch):
    fake = Fake(enabled=True)
    monkeypatch.setattr(bambuddy, 'Client', lambda *a, **k: fake)
    result = bambuddy.inventory()
    assert result['state'] == 'online'
    assert [i['id'] for i in result['items']] == [6]
    assert result['items'][0]['remaining_weight'] == 140
    assert 'inventory/spools' not in fake.gets


def test_inventory_keeps_builtin_rows_when_spoolman_is_off(workspace, monkeypatch):
    fake = Fake(enabled=False)
    monkeypatch.setattr(bambuddy, 'Client', lambda *a, **k: fake)
    assert [i['id'] for i in bambuddy.inventory()['items']] == [1]
    assert not any(p.startswith('spoolman/inventory') for p in fake.gets)


@pytest.mark.parametrize('status', [{'enabled': 'yes'}, {}, [], None])
def test_unreadable_inventory_mode_is_never_guessed(workspace, monkeypatch, status):
    fake = Fake(enabled=False)
    fake.status = status
    monkeypatch.setattr(bambuddy, 'Client', lambda *a, **k: fake)
    assert bambuddy.inventory()['state'] == 'unavailable'
    assert fake.gets == ['spoolman/status']


def test_spoolman_slot_assignment_identifies_the_loaded_spool():
    assignments, spools = bambuddy.read_inventory(Fake(enabled=True))
    assert assignments == [{'printer_id': 1, 'ams_id': 0, 'tray_id': 0, 'spool_id': 6}]
    status = {'id': 1, 'connected': True, 'last_ams_update': 1000,
              'ams': [{'id': 0, 'tray': [{'id': 0, 'exists': True, 'tray_type': 'PETG',
                                          'tray_sub_brands': 'PETG Basic', 'tray_color': '000000FF'}]}]}
    slot = materials.slot_overview(status, assignments, spools, now=1010)['modules'][0]['slots'][0]
    assert slot['spool_id'] == 6 and slot['assignment_matches'] is True


def register(fake, spool, request='spool-1'):
    return material_intake.register(spool, 'User confirmed this spool', request, lambda write: fake)


def test_intake_writes_to_spoolman_and_reads_it_back(workspace):
    fake = Fake(enabled=True)
    result = register(fake, {'material': 'PLA', 'color_name': 'White', 'label_weight': 1000})
    assert result['spool']['id'] == 101 and result['replayed'] is False
    path, payload = fake.posts[0]
    assert path == 'spoolman/inventory/spools' and 'data_origin' not in payload
    assert payload['label_weight'] == 1000 and '[PrintLab intake ' in payload['note']
    assert register(fake, {'material': 'PLA', 'color_name': 'White', 'label_weight': 1000})['replayed']
    assert len(fake.posts) == 1


@pytest.mark.parametrize('spool,message', [
    ({'material': 'PLA'}, 'label weight'),
    ({'material': 'PLA', 'label_weight': 0}, 'label weight'),
    ({'material': 'PLA', 'label_weight': 1000, 'material_number': 'A01'}, 'material_number'),
])
def test_intake_refuses_facts_spoolman_cannot_store(workspace, spool, message):
    fake = Fake(enabled=True)
    with pytest.raises(core.WorkflowError, match=message):
        register(fake, spool)
    assert fake.posts == []
