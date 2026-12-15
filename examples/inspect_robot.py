"""Read the adapter description and feedback without issuing any commands."""
import argparse
import json
from urllib.request import urlopen


def inspect(base_url):
    def get(endpoint):
        with urlopen(base_url.rstrip('/') + '/api/' + endpoint, timeout=5) as response:
            return json.load(response)

    capabilities = get('capabilities')
    state = get('state')
    print(capabilities['name'], '(' + capabilities['mode'] + ')')
    for arm in capabilities['arms']:
        feedback = state['arms'][arm['id']]
        print(arm['name'], 'ready' if feedback['ready'] else feedback['reason'])
        if feedback['measured'] is None or feedback['target'] is None:
            continue
        for i, joint in enumerate(arm['joints']):
            measured = feedback['measured']['joints_deg'][i]
            target = feedback['target']['joints_deg'][i]
            print(f"  {i+1}  {joint['name']}  {measured:.2f}° measured  {target:.2f}° target")
    for camera in capabilities['cameras']:
        status = state['cameras'][camera['id']]
        print(camera['name'], f"{status['fps']:.1f} FPS" if status['ok'] else 'waiting for a frame')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8780')
    inspect(parser.parse_args().url)
