"""Пакеты помощника bormotograf-native версии N на PyPI: сколько их и из какого коммита собраны.

Печатает "<число пакетов> <коммит>". Коммит - из аттестации PyPI (сертификат Sigstore,
расширение 1.3.6.1.4.1.57264.1.3 - коммит workflow): по нему выпуск сверяет native/, даже
если метку выпуска помощника потом перенесли (#155). Нет версии на PyPI - "0 -".
"""

import base64
import json
import subprocess
import sys
import urllib.error
import urllib.request

PYPI = "https://pypi.org"


def main(version):
    try:
        with urllib.request.urlopen(f"{PYPI}/pypi/bormotograf-native/{version}/json", timeout=30) as r:
            files = [f["filename"] for f in json.load(r)["urls"]]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print("0 -")
            return
        raise
    url = f"{PYPI}/integrity/bormotograf-native/{version}/{files[0]}/provenance"
    with urllib.request.urlopen(url, timeout=30) as r:
        provenance = json.load(r)
    der = base64.b64decode(provenance["attestation_bundles"][0]["attestations"][0]
                           ["verification_material"]["certificate"])
    text = subprocess.run(["openssl", "x509", "-inform", "der", "-noout", "-text"], input=der,
                          capture_output=True, check=True).stdout.decode()
    lines = text.splitlines()
    commit = next(lines[i + 1].strip() for i, line in enumerate(lines) if "1.3.6.1.4.1.57264.1.3:" in line)
    print(len(files), commit)


if __name__ == "__main__":
    main(sys.argv[1])
