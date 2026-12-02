"""Device-independent display measures, explicit source mappings and unit rules.

Original observations never change. Conversions are named, versioned functions,
not executable formulas from data. Affine factors and offsets use exact rationals.
"""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
import json
import re


SCHEMA = """
CREATE TABLE IF NOT EXISTS dashboard_measures (
    id INTEGER PRIMARY KEY, canonical_key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL, standard_unit TEXT, dimension TEXT NOT NULL,
    domain TEXT NOT NULL, category TEXT NOT NULL, mapping_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS unit_conversions (
    id INTEGER PRIMARY KEY, rule_key TEXT NOT NULL UNIQUE,
    input_unit TEXT, output_unit TEXT, formula_key TEXT NOT NULL,
    parameters_json TEXT NOT NULL, rule_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS measurement_mappings (
    id INTEGER PRIMARY KEY, source_key TEXT NOT NULL UNIQUE,
    source_metric TEXT NOT NULL, source_unit TEXT, source_kind TEXT NOT NULL,
    source_method TEXT, source_device_json TEXT NOT NULL, source_specimen TEXT,
    dashboard_measure_id INTEGER NOT NULL REFERENCES dashboard_measures(id),
    conversion_id INTEGER NOT NULL REFERENCES unit_conversions(id),
    mapping_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS measurement_mapping_lookup ON measurement_mappings
    (source_kind, source_metric, source_unit, source_method);
CREATE TABLE IF NOT EXISTS dashboard_limits (
    id INTEGER PRIMARY KEY, measure_id INTEGER NOT NULL REFERENCES dashboard_measures(id),
    low TEXT, high TEXT, unit TEXT, label TEXT NOT NULL,
    origin TEXT NOT NULL, source_ref TEXT, enabled INTEGER NOT NULL DEFAULT 0,
    CHECK (low IS NOT NULL OR high IS NOT NULL), CHECK (enabled IN (0,1))
);
CREATE TABLE IF NOT EXISTS derived_measure_rules (
    id INTEGER PRIMARY KEY, measure_id INTEGER NOT NULL UNIQUE REFERENCES dashboard_measures(id),
    input_measure_id INTEGER NOT NULL REFERENCES dashboard_measures(id),
    formula_key TEXT NOT NULL, parameters_json TEXT NOT NULL, rule_version TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
);
CREATE TABLE IF NOT EXISTS derived_rule_sources (
    rule_id INTEGER NOT NULL REFERENCES derived_measure_rules(id),
    source_id INTEGER NOT NULL REFERENCES sources(id), source_row INTEGER NOT NULL,
    PRIMARY KEY (rule_id,source_id,source_row)
);
CREATE VIEW IF NOT EXISTS dashboard_observations AS
SELECT o.*, m.id AS source_measure_id, m.dashboard_measure_id, m.conversion_id
FROM observations o LEFT JOIN measurement_mappings m ON
    m.source_metric=o.metric AND m.source_kind=o.source_kind
    AND m.source_unit IS o.original_unit AND m.source_method IS o.measurement_method
    AND m.source_specimen IS o.specimen_type AND m.source_device_json=o.device_json;
"""


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class Unit:
    dimension: str
    label: str | None
    factor: Fraction = Fraction(1)
    offset: Fraction = Fraction(0)
    preferred: str | None = None


def unit(value):
    if value is None or not value.strip():
        return Unit("unknown", None)
    name = re.sub(r"\s+", "", value).replace("μ", "µ")
    mass = {'kg': ('kg', '1'), 'g': ('g', '.001'), 'mg': ('mg', '.000001'),
            'ug': ('µg', '.000000001'), 'µg': ('µg', '.000000001'),
            'lb': ('lb', '.45359237'), 'lbs': ('lb', '.45359237'),
            'pound': ('lb', '.45359237'), 'pounds': ('lb', '.45359237'),
            'st': ('st', '6.35029318'), 'stone': ('st', '6.35029318'), 'stones': ('st', '6.35029318')}
    if name in mass:
        label, factor = mass[name]
        return Unit('mass', label, Fraction(factor), preferred='kg')
    if name in ('C', '°C', 'degC', 'celsius'):
        return Unit('temperature', '°C', preferred='°C')
    if name in ('F', '°F', 'degF', 'fahrenheit'):
        return Unit('temperature', '°F', Fraction(5, 9), Fraction(-160, 9), '°C')
    if name == 'K':
        return Unit('temperature', 'K', Fraction(1), Fraction('-273.15'), '°C')
    lengths = {'m': ('m', '1'), 'cm': ('cm', '.01'), 'mm': ('mm', '.001'),
               'in': ('in', '.0254'), 'inch': ('in', '.0254'), 'ft': ('ft', '.3048')}
    if name in lengths:
        label, factor = lengths[name]
        return Unit('length', label, Fraction(factor), preferred='cm')
    if name in ('%', '%HCT'):
        return Unit('percentage', '%', preferred='%')
    if name in ('L/L', 'l/l'):
        return Unit('percentage', 'L/L', Fraction(100), preferred='%')
    if name in ('kg/m²', 'kg/m2', 'kg/m^2'):
        return Unit('bmi', 'kg/m²', preferred='kg/m²')
    prefixes = {'': Fraction(1), 'm': Fraction(1, 1000), 'u': Fraction(1, 10**6),
                'µ': Fraction(1, 10**6), 'n': Fraction(1, 10**9), 'p': Fraction(1, 10**12)}
    match = re.fullmatch(r'([muµnp]?)(mol|g|IU|U)/([muµndc]?)([Ll])', name)
    if match:
        prefix, quantity, denominator, _ = match.groups()
        volumes = prefixes | {'d': Fraction(1, 10), 'c': Fraction(1, 100)}
        factor = prefixes[prefix] / volumes[denominator]
        label = prefix.replace('u', 'µ') + quantity + '/' + denominator.replace('u', 'µ') + 'L'
        # Mass and amount concentrations deliberately have different dimensions.
        return Unit('concentration:' + quantity, label, factor, preferred=label)
    return Unit('literal:' + name, name, preferred=name)


def concept(metric, original_unit):
    label = ' '.join(re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', metric).split())
    suffix = re.search(r'\s*\(([^()]*)\)$', label)
    if suffix and original_unit and unit(suffix[1]).label == unit(original_unit).label:
        label = label[:suffix.start()].strip()
    normalized = label.casefold()
    aliases = {'body weight': 'Weight', 'bodyweight': 'Weight', 'weight': 'Weight',
               'body mass index': 'BMI', 'bmi': 'BMI', 'temperature': 'Temperature',
               'body temperature': 'Temperature', 'hemoglobin': 'Haemoglobin',
               'haemoglobin': 'Haemoglobin', 'hematocrit': 'Haematocrit', 'haematocrit': 'Haematocrit'}
    label = aliases.get(normalized, label)
    return label.casefold(), label


def domain(record):
    specimen = (record.get('specimen_type') or '').strip().casefold()
    if 'urine' in specimen or record['source_kind'] == 'urine_strip_camera':
        return 'urine'
    if specimen and not any(word in specimen for word in ('blood', 'serum', 'plasma')):
        return 'specimen:' + specimen
    return 'general'


def category(label, scope):
    if scope == 'urine':
        return 'Urine'
    name = label.casefold()
    rules = [('Body measurements', ('weight', 'bmi', 'fat', 'muscle', 'bone', 'lean', 'hydration', 'temperature', 'height', 'bsa')),
             ('Heart & blood pressure', ('systolic', 'diastolic', 'blood pressure', 'pulse', 'heart', 'map')),
             ('Blood glucose', ('glucose', 'hba1c', 'a1c', 'blood sugar', 'ketone')),
             ('Cholesterol', ('cholesterol', 'triglycer', 'hdl', 'ldl')),
             ('Kidney & electrolytes', ('creatinine', 'urea', 'egfr', 'filtration', 'sodium', 'potassium', 'calcium', 'magnesium', 'urate')),
             ('Liver & proteins', ('bilirubin', 'alanine', 'aspartate', 'alkaline', 'gamma', 'albumin', 'protein')),
             ('Blood count', ('haemoglobin', 'hemoglobin', 'haematocrit', 'hematocrit', 'platelet', 'neutrophil', 'lymphocyte', 'monocyte', 'eosinophil', 'basophil', 'red cell', 'white cell', 'mcv', 'mch')),
             ('Thyroid', ('thyroid', 'tsh', 'thyroxine')),
             ('Inflammation', ('reactive', 'crp', 'esr')),
             ('Activity', ('steps', 'sleep', 'activity'))]
    return next((title for title, words in rules if any(word in name for word in words)), 'Other measurements')


def source_key(record):
    device = record.get('device', {})
    if 'device_json' in record:
        device = json.loads(record['device_json'])
    return encoded([record['source_kind'], record['metric'], record['original_unit'],
                    record.get('measurement_method'), device, record.get('specimen_type')])


def conversion_parameters(input_unit, output_unit):
    source, target = unit(input_unit), unit(output_unit)
    if source.dimension != target.dimension:
        raise ValueError('Different unit dimensions require an explicit substance-specific rule')
    factor = source.factor / target.factor
    offset = (source.offset - target.offset) / target.factor
    return {'factor_numerator': str(factor.numerator), 'factor_denominator': str(factor.denominator),
            'offset_numerator': str(offset.numerator), 'offset_denominator': str(offset.denominator)}


def convert(value, rule):
    if rule['formula_key'] != 'affine_v1':
        raise ValueError('Conversion formula is not registered')
    params = json.loads(rule['parameters_json'])
    factor = Fraction(int(params['factor_numerator']), int(params['factor_denominator']))
    offset = Fraction(int(params['offset_numerator']), int(params['offset_denominator']))
    if factor <= 0:
        raise ValueError('Display conversion must preserve ordering')
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError('A finite numeric value is required')
    result = Fraction(number) * factor + offset
    with localcontext() as context:
        context.prec = 28
        return format(Decimal(result.numerator) / Decimal(result.denominator), 'f')


def sync_mappings(connection):
    rows = connection.execute('''SELECT DISTINCT metric,original_unit,source_kind,measurement_method,device_json,specimen_type
        FROM observations ORDER BY CASE WHEN source_kind='laboratory' THEN 0 ELSE 1 END,metric,original_unit''').fetchall()
    for raw in rows:
        record = dict(raw)
        key = source_key(record)
        if connection.execute('SELECT 1 FROM measurement_mappings WHERE source_key=?', (key,)).fetchone():
            continue
        name, label = concept(record['metric'], record['original_unit'])
        spec = unit(record['original_unit'])
        scope = domain(record)
        canonical = encoded([name, spec.dimension, scope])
        measure = connection.execute('SELECT * FROM dashboard_measures WHERE canonical_key=?', (canonical,)).fetchone()
        if measure is None:
            connection.execute('''INSERT INTO dashboard_measures
                (canonical_key,label,standard_unit,dimension,domain,category,mapping_version) VALUES (?,?,?,?,?,?,?)''',
                (canonical, label, spec.preferred, spec.dimension, scope, category(label, scope), '1'))
            measure = connection.execute('SELECT * FROM dashboard_measures WHERE canonical_key=?', (canonical,)).fetchone()
        params = conversion_parameters(record['original_unit'], measure['standard_unit'])
        rule_key = encoded([record['original_unit'], measure['standard_unit'], 'affine_v1', params])
        connection.execute('''INSERT OR IGNORE INTO unit_conversions
            (rule_key,input_unit,output_unit,formula_key,parameters_json,rule_version) VALUES (?,?,?,?,?,?)''',
            (rule_key, record['original_unit'], measure['standard_unit'], 'affine_v1', encoded(params), '1'))
        rule_id = connection.execute('SELECT id FROM unit_conversions WHERE rule_key=?', (rule_key,)).fetchone()[0]
        connection.execute('''INSERT INTO measurement_mappings
            (source_key,source_metric,source_unit,source_kind,source_method,source_device_json,source_specimen,
             dashboard_measure_id,conversion_id,mapping_version) VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (key, record['metric'], record['original_unit'], record['source_kind'], record['measurement_method'],
             record['device_json'], record['specimen_type'], measure['id'], rule_id, '1'))
    sync_bmi_rule(connection)


def sync_bmi_rule(connection):
    heights, evidence = set(), set()
    for row in connection.execute('SELECT source_id,metadata_json FROM imports'):
        for entry in json.loads(row['metadata_json']).get('static_rows', []):
            values = {key.casefold(): value for key, value in entry.get('values', {}).items()}
            field = str(values.get('field', values.get('name', ''))).strip().casefold()
            if field not in ('height', 'height_cm', 'height_m', 'height (cm)', 'height (m)', 'stature'):
                continue
            original_unit = values.get('units', values.get('unit'))
            if not isinstance(original_unit, (str, type(None))):
                continue
            if unit(original_unit).dimension != 'length':
                continue
            try:
                value = convert(values['value'], {'formula_key': 'affine_v1', 'parameters_json': encoded(conversion_parameters(original_unit, 'm'))})
                if Decimal(value) > 0:
                    heights.add(Decimal(value))
                    evidence.add((row['source_id'], entry.get('source_row', 0)))
            except (ValueError, ArithmeticError, KeyError):
                continue
    weight = connection.execute("SELECT * FROM dashboard_measures WHERE label='Weight' AND dimension='mass' AND domain='general'").fetchone()
    if not weight:
        return
    key = encoded(['bmi', 'bmi', 'general'])
    existing = connection.execute('SELECT id FROM dashboard_measures WHERE canonical_key=?', (key,)).fetchone()
    if len(heights) != 1:
        if existing:
            connection.execute('UPDATE derived_measure_rules SET enabled=0 WHERE measure_id=?', (existing['id'],))
        return
    connection.execute('''INSERT OR IGNORE INTO dashboard_measures
        (canonical_key,label,standard_unit,dimension,domain,category,mapping_version) VALUES (?,?,?,?,?,?,?)''',
        (key, 'BMI', 'kg/m²', 'bmi', 'general', 'Body measurements', '1'))
    measure_id = connection.execute('SELECT id FROM dashboard_measures WHERE canonical_key=?', (key,)).fetchone()[0]
    parameters = {'height_m': str(next(iter(heights)))}
    connection.execute('''INSERT OR IGNORE INTO derived_measure_rules
        (measure_id,input_measure_id,formula_key,parameters_json,rule_version,enabled) VALUES (?,?,?,?,?,1)''',
        (measure_id, weight['id'], 'bmi_v1', encoded(parameters), '1'))
    rule = connection.execute('SELECT * FROM derived_measure_rules WHERE measure_id=?', (measure_id,)).fetchone()
    # A changed height needs an explicit temporal rule rather than silently
    # recalculating all historical BMI values with a different profile.
    if json.loads(rule['parameters_json']) != parameters:
        connection.execute('UPDATE derived_measure_rules SET enabled=0 WHERE id=?', (rule['id'],))
        return
    for source_id, source_row in evidence:
        connection.execute('INSERT OR IGNORE INTO derived_rule_sources VALUES (?,?,?)', (rule['id'], source_id, source_row))


def reference_bounds(record):
    reference = record.get('reference_interval')
    if not reference:
        return None
    if isinstance(reference, dict):
        low = next((reference[k] for k in ('low', 'lower', 'lower_bound') if reference.get(k) is not None), None)
        high = next((reference[k] for k in ('high', 'upper', 'upper_bound') if reference.get(k) is not None), None)
        if low is not None or high is not None:
            return {'low': low, 'high': high, 'label': 'Recorded reference range'}
        text = reference.get('source_text', '')
    else:
        text = str(reference)
    text = re.sub(r'(?i)^normal range:\s*', '', text.strip())
    match = re.match(r'^([+-]?\d+(?:\.\d+)?)\s*(?:-|–|to)\s*([+-]?\d+(?:\.\d+)?)(?:\s|$)', text)
    if match:
        return {'low': match[1], 'high': match[2], 'label': 'Recorded reference range'}
    match = re.match(r'^(<=|>=|<|>)\s*([+-]?\d+(?:\.\d+)?)(?:\s|$)', text)
    if match:
        return {'low': match[2] if '>' in match[1] else None, 'high': match[2] if '<' in match[1] else None,
                'low_inclusive': match[1] == '>=', 'high_inclusive': match[1] == '<=', 'label': 'Recorded reference limit'}
    return None


def import_legacy_limits(connection, sources):
    """Retain compatible old chart ranges; conflicting definitions stay disabled."""
    definitions = [dict(row) for row in connection.execute('SELECT * FROM dashboard_measures')]
    candidates = {}
    skipped = 0
    for source in sources:
        for family, settings in source.get('definitions', {}).items():
            if not isinstance(settings, dict):
                continue
            scope = 'urine' if family == 'strip_measurements' else 'general'
            units = settings.get('units', {})
            for metric, bounds in settings.get('normal_range', {}).items():
                if not isinstance(bounds, (list, tuple)) or len(bounds) != 2 or all(v is None for v in bounds):
                    continue
                source_unit = units.get(metric) if isinstance(units, dict) else units
                name, _ = concept(metric, source_unit)
                for definition in definitions:
                    if definition['domain'] != scope or concept(definition['label'], definition['standard_unit'])[0] != name:
                        continue
                    try:
                        params = conversion_parameters(source_unit, definition['standard_unit'])
                        rule = {'formula_key': 'affine_v1', 'parameters_json': encoded(params)}
                        low, high = [convert(value, rule) if value is not None else None for value in bounds]
                        if low is not None and high is not None and Decimal(low) > Decimal(high):
                            raise ValueError('Reversed reference range')
                    except (ValueError, ArithmeticError, KeyError):
                        skipped += 1
                        continue
                    item = {'low': low, 'high': high, 'unit': definition['standard_unit'],
                            'source_ref': source['source'] + '#' + family + '/' + metric}
                    candidates.setdefault(definition['id'], []).append(item)
    added, enabled, conflicts = 0, 0, 0
    for measure_id, items in candidates.items():
        unique = {(Decimal(item['low']) if item['low'] is not None else None,
                   Decimal(item['high']) if item['high'] is not None else None) for item in items}
        unambiguous = len(unique) == 1
        conflicts += int(not unambiguous)
        for item in items:
            if connection.execute('SELECT 1 FROM dashboard_limits WHERE measure_id=? AND source_ref=?', (measure_id, item['source_ref'])).fetchone():
                continue
            activate = unambiguous and not connection.execute('SELECT 1 FROM dashboard_limits WHERE measure_id=? AND enabled=1', (measure_id,)).fetchone()
            connection.execute('''INSERT INTO dashboard_limits (measure_id,low,high,unit,label,origin,source_ref,enabled)
                VALUES (?,?,?,?,?,?,?,?)''', (measure_id, item['low'], item['high'], item['unit'], 'Configured range',
                                            'legacy_dashboard_config', item['source_ref'], int(activate)))
            added += 1
            enabled += int(activate)
    return {'ranges_retained': added, 'ranges_enabled': enabled, 'conflicting_measures_held': conflicts,
            'incompatible_ranges_skipped': skipped}


def project(connection, records):
    definitions = {row['id']: dict(row) for row in connection.execute('SELECT * FROM dashboard_measures')}
    rules = {row['id']: dict(row) for row in connection.execute('SELECT * FROM unit_conversions')}
    mappings = {row['source_key']: dict(row) for row in connection.execute('SELECT * FROM measurement_mappings')}
    calculated = []
    for raw_rule in connection.execute('SELECT * FROM derived_measure_rules WHERE enabled=1'):
        derived = dict(raw_rule)
        if derived['formula_key'] != 'bmi_v1':
            continue
        try:
            height = Decimal(json.loads(derived['parameters_json'])['height_m'])
        except (ValueError, ArithmeticError, KeyError):
            continue
        if not height.is_finite() or height <= 0:
            continue
        for record in records:
            mapping = mappings.get(source_key(record))
            if not mapping or mapping['dashboard_measure_id'] != derived['input_measure_id'] or record['numeric_value'] is None:
                continue
            weight = convert(record['numeric_value'], rules[mapping['conversion_id']])
            weight_unit = definitions[derived['input_measure_id']]['standard_unit']
            kilograms = convert(weight, {'formula_key': 'affine_v1', 'parameters_json': encoded(conversion_parameters(weight_unit, 'kg'))})
            if Decimal(kilograms) <= 0:
                continue
            with localcontext() as context:
                context.prec = 28
                bmi = format(Decimal(kilograms) / height ** 2, 'f')
            calculated.append({**record, 'id': -record['id'], 'metric': 'BMI', 'original_value': bmi,
                               'original_unit': 'kg/m²', 'numeric_value': bmi, 'value_type': 'numeric',
                               'source_kind': 'calculated', 'measurement_method': 'BMI calculation v1',
                               'value_origin': 'calculated', 'reference_interval': None, 'device': {}, 'notes': {},
                               'flags': list(record['flags']) + ['calculated_bmi', 'uses_recorded_static_height'],
                               'calculated_measure_id': derived['measure_id'], 'calculation_rule_id': derived['id'],
                               'calculation': 'Weight (kg) / recorded height (m)²', 'input_observation_id': record['id']})
    records.extend(calculated)
    groups = {}
    for record in records:
        mapping = mappings.get(source_key(record))
        if record.get('calculated_measure_id'):
            definition = definitions[record['calculated_measure_id']]
            key = str(definition['id'])
            rule = {'formula_key': 'affine_v1', 'parameters_json': encoded(conversion_parameters('kg/m²', 'kg/m²'))}
        elif mapping is None:
            # A legacy collector may add a new source before its registry backfill.
            # Show it unconverted instead of guessing or writing in a read-only view.
            name, label = concept(record['metric'], record['original_unit'])
            spec = unit(record['original_unit'])
            scope = domain(record)
            definition = {'id': None, 'label': label, 'standard_unit': record['original_unit'],
                          'category': category(label, scope), 'domain': scope}
            key = 'unmapped:' + encoded([name, spec.dimension, scope, record['original_unit']])
            rule = {'formula_key': 'affine_v1', 'parameters_json': encoded(conversion_parameters(record['original_unit'], record['original_unit']))}
        else:
            definition = definitions[mapping['dashboard_measure_id']]
            key = str(definition['id'])
            rule = rules[mapping['conversion_id']]
        record.update(group=key, display_metric=definition['label'], display_unit=definition['standard_unit'],
                      display_value=record['original_value'], display_numeric_value=None,
                      display_reference=None, display_status=None,
                      source_measure_id=mapping['id'] if mapping else None,
                      dashboard_measure_id=definition['id'], conversion_rule_id=mapping['conversion_id'] if mapping else None)
        if record['numeric_value'] is not None:
            try:
                if 'output_unit' in rule and unit(rule['output_unit']).label != unit(definition['standard_unit']).label:
                    raise ValueError('Conversion output and standard unit disagree')
                number = convert(record['numeric_value'], rule)
                record['display_numeric_value'] = number
                record['display_value'] = (record['qualifier'] if record['qualifier'] not in (None, '=') else '') + number
                bounds = reference_bounds(record)
                if bounds:
                    record['display_reference'] = {k: convert(bounds[k], rule) if bounds.get(k) is not None else None for k in ('low', 'high')}
                    record['display_reference']['label'] = bounds['label']
                    for field in ('low_inclusive', 'high_inclusive'):
                        record['display_reference'][field] = bounds.get(field, True)
            except (ValueError, ArithmeticError, KeyError):
                record['display_unit'] = record['original_unit']
                record.update(display_value=record['original_value'], display_numeric_value=None, display_reference=None)
                record['flags'].append('display_conversion_needs_review')
        group = groups.setdefault(key, {'key': key, 'id': definition['id'], 'metric': definition['label'],
                                       'unit': definition['standard_unit'], 'category': definition['category'],
                                       'domain': definition['domain'], 'count': 0, 'reference_range': None})
        group['count'] += 1
    limits = {}
    for row in connection.execute('SELECT * FROM dashboard_limits WHERE enabled=1 ORDER BY id'):
        limits[str(row['measure_id'])] = dict(row)
    for group in groups.values():
        members = sorted([r for r in records if r['group'] == group['key']], key=lambda r: (r['date'] or '', r.get('input_observation_id', r['id'])), reverse=True)
        configured = limits.get(group['key'])
        if members and members[0]['display_reference']:
            group['reference_range'] = members[0]['display_reference']
        elif configured:
            rule = {'formula_key': 'affine_v1', 'parameters_json': encoded(conversion_parameters(configured['unit'], group['unit']))}
            group['reference_range'] = {k: convert(configured[k], rule) if configured[k] is not None else None for k in ('low', 'high')}
            group['reference_range']['label'] = configured['label']
        for record in members:
            bounds = record['display_reference'] or group['reference_range']
            if bounds and record['display_numeric_value'] is not None and record['qualifier'] == '=':
                number = Decimal(record['display_numeric_value'])
                below = bounds['low'] is not None and (number < Decimal(bounds['low']) or number == Decimal(bounds['low']) and bounds.get('low_inclusive') is False)
                above = bounds['high'] is not None and (number > Decimal(bounds['high']) or number == Decimal(bounds['high']) and bounds.get('high_inclusive') is False)
                record['display_status'] = 'low' if below else 'high' if above else 'in_range'
            if record['display_status'] is None:
                flag = str(record.get('notes', {}).get('source_abnormal_flag', '')).lower()
                if flag in ('h', 'high', 'l', 'low'):
                    record['display_status'] = 'high' if flag in ('h', 'high') else 'low'
    order = ['Body measurements', 'Heart & blood pressure', 'Blood glucose', 'Cholesterol',
             'Kidney & electrolytes', 'Liver & proteins', 'Blood count', 'Thyroid',
             'Inflammation', 'Urine', 'Activity', 'Other measurements']
    return sorted(groups.values(), key=lambda g: (order.index(g['category']) if g['category'] in order else 99,
                                                  g['metric'].casefold(), g['unit'] or ''))
