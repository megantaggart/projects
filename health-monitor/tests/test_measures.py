"""Synthetic tests for device-independent measures and display-only conversions."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from healthdb import dashboard, measures, store


def rule(source, target):
    return {'formula_key': 'affine_v1', 'parameters_json': json.dumps(measures.conversion_parameters(source, target))}


class ConversionTests(unittest.TestCase):
    def test_mass_and_temperature_use_exact_factors_and_offsets(self):
        self.assertEqual(measures.convert('1', rule('stone', 'kg')), '6.35029318')
        self.assertEqual(measures.convert('100', rule('lb', 'kg')), '45.359237')
        self.assertEqual(measures.convert('98.6', rule('F', 'C')), '37')
        self.assertEqual(measures.convert('0', rule('C', 'F')), '32')

    def test_concentration_prefixes_and_volumes(self):
        self.assertEqual(measures.convert('1', rule('ug/mL', 'mg/L')), '1')
        self.assertEqual(measures.convert('1', rule('mol/dL', 'mmol/L')), '10000')
        self.assertEqual(measures.convert('1', rule('mol/mL', 'mol/L')), '1000')
        self.assertEqual(measures.convert('10', rule('g/dL', 'g/L')), '100')
        self.assertEqual(measures.convert('1', rule('umol/L', 'nmol/L')), '1000')

    def test_mass_to_amount_needs_a_substance_specific_rule(self):
        with self.assertRaises(ValueError):
            measures.conversion_parameters('ug/mL', 'mmol/L')

    def test_formula_data_is_never_executed(self):
        with self.assertRaises(ValueError):
            measures.convert('10', {'formula_key': '__import__("os")', 'parameters_json': '{}'})


class MappingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'synthetic.sqlite3'
        for name in ('require_nas_path', 'require_nas_source'):
            context = patch('healthdb.store.' + name, side_effect=Path)
            context.start()
            self.addCleanup(context.stop)
        self.connection = store.connect(self.path)
        self.addCleanup(self.connection.close)

    def add(self, identifier, metric, value, unit, **extra):
        item = {'record_id': identifier, 'source_kind': 'home_measurement', 'metric': metric,
                'value': value, 'unit': unit, 'measured_at': '2026-01-01T12:00:00+00:00', **extra}
        return store.import_parsed(self.connection, self.path.parent / 'synthetic.json', json.dumps(item).encode(),
                                   'test', 'synthetic', {'observations': [item], 'issues': [], 'metadata': {}})

    def test_replacement_devices_share_a_measure_but_keep_raw_records_and_ids(self):
        self.add('old', 'Body weight', '10', 'stone', device={'model': 'Synthetic old device'})
        self.add('new', 'Weight', '64.25', 'kg', device={'model': 'Synthetic replacement'})
        raw_before = [tuple(r) for r in self.connection.execute('SELECT * FROM observations ORDER BY id')]
        result = dashboard.snapshot(self.connection)
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(result['groups'][0]['unit'], 'kg')
        self.assertEqual(result['records'][0]['display_numeric_value'], '63.5029318')
        self.assertEqual(result['records'][0]['original_value'], '10')
        self.assertNotEqual(result['records'][0]['source_measure_id'], result['records'][1]['source_measure_id'])
        self.assertEqual(result['records'][0]['dashboard_measure_id'], result['records'][1]['dashboard_measure_id'])
        self.assertEqual(raw_before, [tuple(r) for r in self.connection.execute('SELECT * FROM observations ORDER BY id')])
        self.assertEqual(self.connection.execute('SELECT count(*) FROM dashboard_observations WHERE dashboard_measure_id IS NOT NULL').fetchone()[0], 2)

    def test_bounds_and_numeric_qualifiers_are_converted_without_becoming_exact(self):
        self.add('bounded', 'Temperature', '<98.6', 'F', reference_interval={'source_text': '95 - 104 F'})
        result = dashboard.snapshot(self.connection)['records'][0]
        self.assertEqual(result['display_value'], '<37')
        self.assertEqual(result['display_reference']['low'], '35')
        self.assertEqual(result['display_reference']['high'], '40')
        self.assertIsNone(result['display_status'])

    def test_exclusive_reference_boundary_is_respected(self):
        self.add('boundary', 'Synthetic analyte', '5', 'test', reference_interval={'source_text': '<5 test'})
        result = dashboard.snapshot(self.connection)['records'][0]
        self.assertEqual(result['display_status'], 'high')

    def test_urine_and_blood_remain_different_measures(self):
        self.add('blood', 'Glucose', '4.5', 'mmol/L', source_kind='laboratory', specimen_type='Blood')
        self.add('urine', 'Glucose', '4.5', 'mmol/L', source_kind='urine_strip_camera')
        self.assertEqual(len(dashboard.snapshot(self.connection)['groups']), 2)

    def test_categorical_results_are_not_invented_numeric_values(self):
        self.add('category', 'Synthetic analyte', 'Negative', 'mg/L', value_type='category')
        result = dashboard.snapshot(self.connection)['records'][0]
        self.assertEqual(result['display_value'], 'Negative')
        self.assertIsNone(result['display_numeric_value'])

    def test_unregistered_conversion_is_withheld_from_numeric_plot(self):
        self.add('one', 'Weight', '70', 'kg')
        with self.connection:
            self.connection.execute("UPDATE unit_conversions SET formula_key='unregistered_formula'")
        result = dashboard.snapshot(self.connection)['records'][0]
        self.assertIsNone(result['display_numeric_value'])
        self.assertEqual(result['original_value'], '70')
        self.assertIn('display_conversion_needs_review', result['flags'])

    def test_legacy_chart_ranges_are_retained_and_idempotent(self):
        self.add('weight', 'Weight', '110', 'kg')
        sources = [{'source': '/synthetic/metrics.yaml', 'definitions': {
            'Body': {'units': {'Weight': 'kg'}, 'normal_range': {'Weight': [50, 100]}}}}]
        with self.connection:
            result = measures.import_legacy_limits(self.connection, sources)
        self.assertEqual(result['ranges_enabled'], 1)
        self.assertEqual(dashboard.snapshot(self.connection)['records'][0]['display_status'], 'high')
        with self.connection:
            again = measures.import_legacy_limits(self.connection, sources)
        self.assertEqual(again['ranges_retained'], 0)

    def test_conflicting_legacy_ranges_are_not_arbitrarily_chosen(self):
        self.add('weight', 'Weight', '110', 'kg')
        sources = [{'source': '/synthetic/metrics.yaml', 'definitions': {
            'DeviceOne': {'units': {'Weight': 'kg'}, 'normal_range': {'Weight': [50, 100]}},
            'DeviceTwo': {'units': {'Weight': 'kg'}, 'normal_range': {'Weight': [60, 90]}}}}]
        with self.connection:
            result = measures.import_legacy_limits(self.connection, sources)
        self.assertEqual(result['ranges_retained'], 2)
        self.assertEqual(result['ranges_enabled'], 0)
        self.assertIsNone(dashboard.snapshot(self.connection)['records'][0]['display_status'])

    def test_recorded_lab_range_takes_precedence_over_old_chart_default(self):
        self.add('one', 'Synthetic analyte', '20', 'test', reference_interval={'source_text': '10 - 30 test'})
        measure_id = self.connection.execute('SELECT id FROM dashboard_measures').fetchone()[0]
        with self.connection:
            self.connection.execute('''INSERT INTO dashboard_limits
                (measure_id,low,high,unit,label,origin,enabled) VALUES (?,?,?,?,?,?,1)''',
                (measure_id, '1', '5', 'test', 'Configured range', 'legacy_dashboard_config'))
        result = dashboard.snapshot(self.connection)
        self.assertEqual(result['groups'][0]['reference_range']['high'], '30')
        self.assertEqual(result['records'][0]['display_status'], 'in_range')

    def height(self, identifier, value):
        return store.import_parsed(self.connection, self.path.parent / (identifier + '.csv'), identifier.encode(),
                                   'static', 'synthetic', {'observations': [], 'issues': [], 'metadata': {
                                       'static_rows': [{'source_row': 2, 'values': {'field': 'height', 'value': value, 'units': 'cm'}}]}})

    def test_bmi_is_calculated_from_recorded_inputs_without_inserting_fake_readings(self):
        self.height('height-source', '180')
        self.add('weight', 'Weight', '75', 'kg')
        result = dashboard.snapshot(self.connection)
        self.assertEqual(result['summary']['observations'], 1)
        self.assertEqual(result['summary']['calculated'], 1)
        bmi = next(row for row in result['records'] if row.get('calculation'))
        self.assertEqual(bmi['display_unit'], 'kg/m²')
        self.assertTrue(bmi['display_numeric_value'].startswith('23.148148'))
        self.assertEqual(bmi['input_observation_id'], 1)
        self.assertEqual(self.connection.execute('SELECT count(*) FROM observations').fetchone()[0], 1)
        self.assertEqual(self.connection.execute('SELECT count(*) FROM derived_rule_sources').fetchone()[0], 1)
        self.assertIsNone(self.connection.execute('PRAGMA foreign_key_check').fetchone())

    def test_conflicting_undated_heights_disable_bmi_instead_of_choosing_one(self):
        self.height('height-one', '180')
        self.add('weight', 'Weight', '75', 'kg')
        self.height('height-two', '170')
        self.assertEqual(dashboard.snapshot(self.connection)['summary']['calculated'], 0)
