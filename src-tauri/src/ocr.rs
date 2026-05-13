use serde::Serialize;

#[derive(Debug, Serialize, Clone)]
pub struct OcrResult {
    pub text: String,
    pub success: bool,
}

#[cfg(target_os = "windows")]
pub fn capture_hwnd_client_and_ocr(
    hwnd: windows::Win32::Foundation::HWND,
) -> Result<OcrResult, Box<dyn std::error::Error>> {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
        SRCCOPY,
    };
    use windows::Win32::UI::WindowsAndMessaging::GetClientRect;

    unsafe {
        if hwnd == HWND::default() {
            return Ok(OcrResult {
                text: String::new(),
                success: false,
            });
        }

        let mut rect = windows::Win32::Foundation::RECT::default();
        GetClientRect(hwnd, &mut rect)?;
        let width = rect.right - rect.left;
        let height = rect.bottom - rect.top;

        if width <= 0 || height <= 0 {
            return Ok(OcrResult {
                text: String::new(),
                success: false,
            });
        }

        let hdc_window = GetDC(Some(hwnd));
        let hdc_mem = CreateCompatibleDC(Some(hdc_window));
        let hbitmap = CreateCompatibleBitmap(hdc_window, width, height);
        let old_bitmap = SelectObject(hdc_mem, hbitmap.into());

        BitBlt(hdc_mem, 0, 0, width, height, Some(hdc_window), 0, 0, SRCCOPY)?;

        let mut bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: width,
                biHeight: -height,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };

        let pixel_count = (width * height) as usize;
        let mut pixels = vec![0u8; pixel_count * 4];
        GetDIBits(
            hdc_mem,
            hbitmap,
            0,
            height as u32,
            Some(pixels.as_mut_ptr().cast()),
            &mut bmi,
            DIB_RGB_COLORS,
        );

        SelectObject(hdc_mem, old_bitmap);
        let _ = DeleteObject(hbitmap.into());
        let _ = DeleteDC(hdc_mem);
        ReleaseDC(Some(hwnd), hdc_window);

        for chunk in pixels.chunks_exact_mut(4) {
            chunk.swap(0, 2);
        }

        let text = run_windows_ocr(&pixels, width as u32, height as u32)?;

        Ok(OcrResult {
            text,
            success: true,
        })
    }
}

#[cfg(target_os = "windows")]
#[allow(dead_code)]
pub fn capture_window_and_ocr() -> Result<OcrResult, Box<dyn std::error::Error>> {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    let hwnd = unsafe { GetForegroundWindow() };
    if hwnd == HWND::default() {
        return Ok(OcrResult {
            text: String::new(),
            success: false,
        });
    }
    capture_hwnd_client_and_ocr(hwnd)
}

#[cfg(target_os = "windows")]
fn run_windows_ocr(
    rgba_pixels: &[u8],
    width: u32,
    height: u32,
) -> Result<String, Box<dyn std::error::Error>> {
    use windows::Graphics::Imaging::{BitmapPixelFormat, SoftwareBitmap};
    use windows::Media::Ocr::OcrEngine;
    use windows::Storage::Streams::DataWriter;

    let writer = DataWriter::new()?;
    writer.WriteBytes(rgba_pixels)?;
    let buffer = writer.DetachBuffer()?;

    let bitmap = SoftwareBitmap::CreateCopyFromBuffer(
        &buffer,
        BitmapPixelFormat::Rgba8,
        width as i32,
        height as i32,
    )?;

    let converted = SoftwareBitmap::Convert(&bitmap, BitmapPixelFormat::Bgra8)?;

    let engine = OcrEngine::TryCreateFromUserProfileLanguages()?;
    let result = engine.RecognizeAsync(&converted)?.get()?;

    Ok(result.Text()?.to_string())
}

#[cfg(not(target_os = "windows"))]
pub fn capture_hwnd_client_and_ocr(
    _hwnd: isize,
) -> Result<OcrResult, Box<dyn std::error::Error>> {
    Ok(OcrResult {
        text: String::new(),
        success: false,
    })
}

#[cfg(not(target_os = "windows"))]
pub fn capture_window_and_ocr() -> Result<OcrResult, Box<dyn std::error::Error>> {
    Ok(OcrResult {
        text: String::new(),
        success: false,
    })
}
