"""Synthetic promtool cases for two independent cluster-health observers."""
import json


def fixtures():
    summaries = {
        'HomelabClusterAPIUnconfirmed': ('critical', 'No fresh healthy cluster API observer is reporting'),
        'HomelabClusterQuorumUnconfirmed': ('critical', 'No fresh observer confirms a linearizable datastore read'),
        'HomelabClusterNodesDegraded': ('warning', 'Cluster node readiness or expected membership is degraded'),
        'HomelabClusterVotersDegraded': ('warning', 'Control-plane voter membership or failure margin is degraded'),
        'HomelabHealthFrontendUnconfirmed': ('critical', 'No fresh healthy observer confirms the health dashboard'),
        'HomelabAlarmFrontendUnconfirmed': ('critical', 'No fresh healthy observer confirms the alarm wall'),
        'HomelabAudiobookshelfFrontendUnconfirmed': ('critical', 'No fresh healthy observer confirms Audiobookshelf'),
        'HomelabDownloaderFrontendUnconfirmed': ('critical', 'No fresh healthy observer confirms the downloader'),
    }
    source_for = {'HomelabClusterAPIUnconfirmed': 'cluster_api', 'HomelabClusterQuorumUnconfirmed': 'cluster_quorum',
                  'HomelabClusterNodesDegraded': 'cluster_nodes', 'HomelabClusterVotersDegraded': 'cluster_voters',
                  'HomelabHealthFrontendUnconfirmed': 'frontend_health', 'HomelabAlarmFrontendUnconfirmed': 'frontend_alarms',
                  'HomelabAudiobookshelfFrontendUnconfirmed': 'frontend_audiobookshelf', 'HomelabDownloaderFrontendUnconfirmed': 'frontend_qbittorrent'}
    def case(name, health_a, health_b, fresh, firing, evaluation='2m'):
        series = []
        for alert, source in source_for.items():
            for observer, health in [('observer-a', health_a.get(source, '1x8')), ('observer-b', health_b.get(source, '1x8'))]:
                labels = '{instance="' + observer + '",source="' + source + '"}'
                series.extend([{'series': 'homelab_status_source_healthy' + labels, 'values': health},
                               {'series': 'homelab_status_source_fresh' + labels, 'values': fresh}])
        tests = []
        for alert in source_for:
            severity, summary = summaries[alert]
            expected = [{'exp_labels': {'severity': severity}, 'exp_annotations': {'summary': summary}}] if alert in firing else []
            tests.append({'eval_time': evaluation, 'alertname': alert, 'exp_alerts': expected})
        return {'name': name, 'interval': '30s', 'input_series': series, 'alert_rule_test': tests}
    failed = {source: '0x8' for source in source_for.values()}
    return {'rule_files': ['/etc/prometheus/rules.json'], 'evaluation_interval': '30s', 'tests': [
        case('one healthy observer prevents false global API or quorum failure',
             {'cluster_api': '0x8', 'cluster_quorum': '0x8'}, {}, '1x8', []),
        case('both unhealthy observers raise global critical conditions', failed, failed, '1x8', list(source_for)),
        case('stale healthy samples cannot confirm quorum or readiness', {}, {}, '0x8', list(source_for)),
        case('a node or voter failure reduces redundancy without claiming quorum lost',
             {'cluster_nodes': '0x8', 'cluster_voters': '0x8'}, {}, '1x8', ['HomelabClusterNodesDegraded', 'HomelabClusterVotersDegraded']),
        case('fresh successful recovery clears prior failures', {s: '0x4 1x3' for s in source_for.values()},
             {s: '0x4 1x3' for s in source_for.values()}, '1x8', [], evaluation='4m'),
        {'name': 'responding unauthenticated downloader is a policy warning, not an outage',
         'interval': '30s', 'input_series': [
             {'series': 'homelab_status_source_healthy{instance="observer-a",source="frontend_qbittorrent"}', 'values': '1x8'},
             {'series': 'homelab_status_source_fresh{instance="observer-a",source="frontend_qbittorrent"}', 'values': '1x8'},
             {'series': 'homelab_status_source_healthy{instance="observer-a",source="qbittorrent_authentication"}', 'values': '0x8'},
             {'series': 'homelab_status_source_fresh{instance="observer-a",source="qbittorrent_authentication"}', 'values': '1x8'}],
         'alert_rule_test': [
             {'eval_time': '2m', 'alertname': 'HomelabDownloaderFrontendUnconfirmed', 'exp_alerts': []},
             {'eval_time': '2m', 'alertname': 'HomelabDownloaderAuthenticationDisabled',
              'exp_alerts': [{'exp_labels': {'severity': 'warning'}, 'exp_annotations': {'summary': 'Downloader API allows unauthenticated LAN access'}}]}]},
        {'name': 'downloader timeout is an outage, not proof of disabled authentication',
         'interval': '30s', 'input_series': [
             {'series': 'homelab_status_source_healthy{instance="observer-a",source="frontend_qbittorrent"}', 'values': '0x8'},
             {'series': 'homelab_status_source_fresh{instance="observer-a",source="frontend_qbittorrent"}', 'values': '1x8'},
             {'series': 'homelab_status_source_healthy{instance="observer-a",source="qbittorrent_authentication"}', 'values': '0x8'},
             {'series': 'homelab_status_source_fresh{instance="observer-a",source="qbittorrent_authentication"}', 'values': '1x8'}],
         'alert_rule_test': [
             {'eval_time': '2m', 'alertname': 'HomelabDownloaderAuthenticationDisabled', 'exp_alerts': []},
             {'eval_time': '2m', 'alertname': 'HomelabDownloaderFrontendUnconfirmed',
              'exp_alerts': [{'exp_labels': {'severity': 'critical'}, 'exp_annotations': {'summary': 'No fresh healthy observer confirms the downloader'}}]}]},
    ]}


if __name__ == '__main__':
    print(json.dumps(fixtures(), indent=2))
