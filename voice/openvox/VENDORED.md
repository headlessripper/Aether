# OpenVox inside Aether

This folder is OpenVox's source, owned by Zashiron and licensed under Zashiron v1.2 (LICENSE here),
carried in Aether's tree instead of installed with pip, so Aether controls its voice stack
end to end (STT, TTS, duplex audio, agents) and improvements can flow back to OpenVox.

- Upstream: github.com/headlessripper/OpenVox (local checkout: Documents/OpenVox-main)
- Taken from: commit 90dcc50 (OpenVox 2.1.0)
- Import name unchanged (`openvox`), so files diff 1:1 with upstream.

Changes made here for Aether are listed in CHANGES-AETHER.md. To compare with or pull from
upstream, and to see what to send back:

    python voice/tools/sync_openvox.py status        # what differs, file by file
    python voice/tools/sync_openvox.py pull FILE...  # take upstream's version of files
    python voice/tools/sync_openvox.py push FILE...  # copy Aether's version to the OpenVox checkout
