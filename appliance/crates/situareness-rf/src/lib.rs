//! `situareness-rf`: pure-Rust SDR hardware topology, fixed-LO channelizer,
//! NOAA SAME/EAS demodulation, Goertzel tone bank, Marine AIS, Mode-S ADS-B,
//! and ECPA-gated loopback trunking adapter.

pub mod adsb;
pub mod ais;
pub mod channelizer;
pub mod hardware;
pub mod same;
pub mod status;
pub mod tones;
pub mod trunk;
