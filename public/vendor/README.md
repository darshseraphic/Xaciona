# Generated local media SDK assets

The optional LiveKit SFU installer (`tools/install-livekit-sfu.ps1`) downloads the pinned `livekit-client@2.26.3` browser UMD bundle into this directory so SPECRI can serve it locally without a runtime CDN dependency.

The generated bundle and its copied upstream license are intentionally ignored by Git. Run the installer on the deployment host before setting `SPECRI_LIVEKIT_ENABLED=1`. See [`../../docs/DEPLOYMENT.md`](../../docs/DEPLOYMENT.md) and [`../../THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md).
