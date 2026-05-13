//! Default playback (render) endpoint master volume via Core Audio.

#[cfg(target_os = "windows")]
pub fn set_default_render_audio_state(percent: Option<u8>, mute: Option<bool>) -> Result<(), String> {
    use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
    use windows::Win32::Media::Audio::{
        eConsole, eRender, IMMDeviceEnumerator, MMDeviceEnumerator,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CLSCTX_ALL, COINIT_MULTITHREADED,
    };

    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);

        let enumerator: IMMDeviceEnumerator =
            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
                .map_err(|e| format!("MMDeviceEnumerator: {}", e))?;

        let device = enumerator
            .GetDefaultAudioEndpoint(eRender, eConsole)
            .map_err(|e| format!("GetDefaultAudioEndpoint: {}", e))?;

        let volume: IAudioEndpointVolume = device
            .Activate(CLSCTX_ALL, None)
            .map_err(|e| format!("Activate IAudioEndpointVolume: {}", e))?;

        if let Some(p) = percent {
            let level = (p.min(100) as f32) / 100.0;
            volume
                .SetMasterVolumeLevelScalar(level, std::ptr::null())
                .map_err(|e| format!("SetMasterVolumeLevelScalar: {}", e))?;
        }

        if let Some(m) = mute {
            volume
                .SetMute(m, std::ptr::null())
                .map_err(|e| format!("SetMute: {}", e))?;
        }
    }

    Ok(())
}

#[cfg(not(target_os = "windows"))]
pub fn set_default_render_audio_state(
    _percent: Option<u8>,
    _mute: Option<bool>,
) -> Result<(), String> {
    Err("Volume control requires Windows".into())
}
