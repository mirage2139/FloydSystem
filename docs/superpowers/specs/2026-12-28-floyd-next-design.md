# FloydSystem Next

Goal: preserve the historical transport display and implement a separate modern,
operator-run data layer: real transport arrival estimates, clear freshness,
deduplicated multilingual-ready announcement events, and a local stop overview.

The existing Python/Kivy and Arduino historical sources are untouched. The new
path uses an official supported transport data source, not scraped private
interfaces. No fake live arrival data; tests alone use clearly labeled fixtures.
No automatic sound, hardware control, or external fleet service is enabled.
The dashboard is read-only and bound to loopback. Full deployment, provider
coverage for a specific Russian city, audio/sign language assets and a production
device-control channel would need separate verification/approval.
