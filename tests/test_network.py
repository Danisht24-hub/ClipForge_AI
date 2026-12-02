import json
import logging

from pipeline.network_manager import NetworkManager


def main():

    logging.basicConfig(
        level=logging.INFO
    )

    network = NetworkManager()

    print("=" * 65)
    print("CLIPFORGE AI — NETWORK CONNECTIVITY")
    print("=" * 65)

    result = network.check_connection()

    print(
        json.dumps(
            result,
            indent=4
        )
    )

    if result["connected"]:

        print("\n[SUCCESS] Network available")

    else:

        print("\n[WARNING] Network unavailable")


if __name__ == "__main__":

    main()
    