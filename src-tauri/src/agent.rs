//! Bounded agent loop: LLM proposes tool calls; we execute via `desktop_tools` and feed results back.

use std::time::Duration;

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter};

use crate::desktop_tools;

const MAX_AGENT_STEPS: usize = 80;

fn http_client() -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(120))
        .connect_timeout(Duration::from_secs(25))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new())
}

fn tools_schema_openai() -> Value {
    json!([
      {"type":"function","function":{"name":"delay_ms","description":"Wait for UI to settle.","parameters":{"type":"object","properties":{"ms":{"type":"integer","description":"Milliseconds (max 300000)"}},"required":["ms"]}}},
      {"type":"function","function":{"name":"send_keys","description":"Tap keys in order (letters, digits, enter, tab, esc, space, arrows, shift, ctrl, alt, win, volume_up, volume_down, volume_mute).","parameters":{"type":"object","properties":{"keys":{"type":"array","items":{"type":"string"}}},"required":["keys"]}}},
      {"type":"function","function":{"name":"hold_key_ms","description":"Hold one key down for duration (e.g. game forward).","parameters":{"type":"object","properties":{"key":{"type":"string"},"duration_ms":{"type":"integer"}},"required":["key","duration_ms"]}}},
      {"type":"function","function":{"name":"mouse_click","description":"Move cursor and left/right click.","parameters":{"type":"object","properties":{"x":{"type":"integer"},"y":{"type":"integer"},"right":{"type":"boolean"}},"required":["x","y"]}}},
      {"type":"function","function":{"name":"capture_screen","description":"Refresh accessibility/OCR context from the monitor under the overlay.","parameters":{"type":"object","properties":{}}}},
      {"type":"function","function":{"name":"list_windows","description":"List visible top-level windows with hwnd (decimal string), title, pid.","parameters":{"type":"object","properties":{}}}},
      {"type":"function","function":{"name":"focus_window","description":"Bring a window to foreground by hwnd from list_windows.","parameters":{"type":"object","properties":{"hwnd":{"type":"string"}},"required":["hwnd"]}}},
      {"type":"function","function":{"name":"close_window","description":"Request close (WM_CLOSE) for one window.","parameters":{"type":"object","properties":{"hwnd":{"type":"string"}},"required":["hwnd"]}}},
      {"type":"function","function":{"name":"close_windows_bulk","description":"WM_CLOSE many windows. MUST set confirm_destructive true (user safety). Max 500 per call.","parameters":{"type":"object","properties":{"hwnds":{"type":"array","items":{"type":"string"}},"confirm_destructive":{"type":"boolean"}},"required":["hwnds","confirm_destructive"]}}},
      {"type":"function","function":{"name":"open_settings","description":"Open a URI via the shell (legacy name). Same as shell_open.","parameters":{"type":"object","properties":{"uri":{"type":"string"}},"required":["uri"]}}},
      {"type":"function","function":{"name":"shell_open","description":"Open URLs, ms-settings:, apps, folders, etc. via ShellExecute (verb open). Blocked schemes: javascript:, vbscript:, data:.","parameters":{"type":"object","properties":{"target":{"type":"string","description":"URI or path to open"}},"required":["target"]}}},
      {"type":"function","function":{"name":"set_brightness","description":"Set built-in display brightness percent (0-100). May fail on external monitors.","parameters":{"type":"object","properties":{"percent":{"type":"integer"}},"required":["percent"]}}},
      {"type":"function","function":{"name":"set_volume_percent","description":"Set default playback (speaker) master volume 0-100 via Windows Core Audio.","parameters":{"type":"object","properties":{"percent":{"type":"integer"}},"required":["percent"]}}},
      {"type":"function","function":{"name":"set_audio_mute","description":"Mute or unmute default playback endpoint.","parameters":{"type":"object","properties":{"mute":{"type":"boolean"}},"required":["mute"]}}},
      {"type":"function","function":{"name":"web_search","description":"Lightweight web lookup via DuckDuckGo Instant Answer API (no API key). Use for Windows how-tos when unsure.","parameters":{"type":"object","properties":{"query":{"type":"string"}},"required":["query"]}}},
      {"type":"function","function":{"name":"uia_invoke","description":"Invoke first UI Automation button/link whose name contains substring (foreground window).","parameters":{"type":"object","properties":{"control_name_substring":{"type":"string"}},"required":["control_name_substring"]}}}
    ])
}

fn gemini_tool_declarations() -> Value {
    json!({
      "functionDeclarations": [
        {"name":"delay_ms","description":"Wait for UI.","parameters":{"type":"OBJECT","properties":{"ms":{"type":"NUMBER"}},"required":["ms"]}},
        {"name":"send_keys","description":"Tap keys in order.","parameters":{"type":"OBJECT","properties":{"keys":{"type":"ARRAY","items":{"type":"STRING"}}},"required":["keys"]}},
        {"name":"hold_key_ms","description":"Hold key.","parameters":{"type":"OBJECT","properties":{"key":{"type":"STRING"},"duration_ms":{"type":"NUMBER"}},"required":["key","duration_ms"]}},
        {"name":"mouse_click","description":"Click screen coords.","parameters":{"type":"OBJECT","properties":{"x":{"type":"NUMBER"},"y":{"type":"NUMBER"},"right":{"type":"BOOLEAN"}},"required":["x","y"]}},
        {"name":"capture_screen","description":"Capture context.","parameters":{"type":"OBJECT","properties":{}}},
        {"name":"list_windows","description":"List windows.","parameters":{"type":"OBJECT","properties":{}}},
        {"name":"focus_window","description":"Focus window.","parameters":{"type":"OBJECT","properties":{"hwnd":{"type":"STRING"}},"required":["hwnd"]}},
        {"name":"close_window","description":"Close one window.","parameters":{"type":"OBJECT","properties":{"hwnd":{"type":"STRING"}},"required":["hwnd"]}},
        {"name":"close_windows_bulk","description":"Bulk WM_CLOSE; confirm_destructive required.","parameters":{"type":"OBJECT","properties":{"hwnds":{"type":"ARRAY","items":{"type":"STRING"}},"confirm_destructive":{"type":"BOOLEAN"}},"required":["hwnds","confirm_destructive"]}},
        {"name":"open_settings","description":"Shell open URI (legacy).","parameters":{"type":"OBJECT","properties":{"uri":{"type":"STRING"}},"required":["uri"]}},
        {"name":"shell_open","description":"ShellExecute open.","parameters":{"type":"OBJECT","properties":{"target":{"type":"STRING"}},"required":["target"]}},
        {"name":"set_brightness","description":"Brightness 0-100.","parameters":{"type":"OBJECT","properties":{"percent":{"type":"NUMBER"}},"required":["percent"]}},
        {"name":"set_volume_percent","description":"Master volume 0-100.","parameters":{"type":"OBJECT","properties":{"percent":{"type":"NUMBER"}},"required":["percent"]}},
        {"name":"set_audio_mute","description":"Mute default playback.","parameters":{"type":"OBJECT","properties":{"mute":{"type":"BOOLEAN"}},"required":["mute"]}},
        {"name":"web_search","description":"DuckDuckGo instant answers.","parameters":{"type":"OBJECT","properties":{"query":{"type":"STRING"}},"required":["query"]}},
        {"name":"uia_invoke","description":"UIA invoke by name substring.","parameters":{"type":"OBJECT","properties":{"control_name_substring":{"type":"STRING"}},"required":["control_name_substring"]}}
      ]
    })
}

fn emit_step(app: &AppHandle, request_id: &str, tool: &str, detail: &str) {
    let _ = app.emit(
        &format!("agent-step-{}", request_id),
        json!({ "tool": tool, "detail": detail }),
    );
}

fn emit_token(app: &AppHandle, request_id: &str, token: &str) {
    let _ = app.emit(
        &format!("ai-stream-{}", request_id),
        json!({ "token": token }),
    );
}

fn emit_done(app: &AppHandle, request_id: &str) {
    let _ = app.emit(
        &format!("ai-stream-{}", request_id),
        json!({ "done": true }),
    );
}

fn agent_system_prompt() -> String {
    "You are a capable Windows desktop assistant with tools. Use tools proactively to complete the user's request. \
     If you are unsure of exact Windows steps, call web_search first, then act. \
     For audio volume use set_volume_percent and/or set_audio_mute; you may also use send_keys with volume_up, volume_down, or volume_mute. \
     To open apps, sites, or Settings pages use shell_open (or open_settings with uri). \
     Hard safety rules (do not violate): (1) Never ask the user for passwords, MFA codes, recovery keys, or banking secrets; never exfiltrate credentials. \
     (2) Do not attempt remote access, keylogging outside this session, installing persistence, or disabling security products. \
     (3) close_windows_bulk MUST include confirm_destructive: true — if the user has not clearly agreed to mass-close, explain and ask first. \
     (4) Be honest when a tool fails; try another approach. \
     You cannot fully take over the machine beyond what these tools allow; stay within the user's visible intent."
        .to_string()
}

pub async fn run_agent_task(
    app: AppHandle,
    api_key: String,
    provider: String,
    request_id: String,
    prompt: String,
    context: String,
    screenshot_mime: Option<String>,
    screenshot_base64: Option<String>,
    allow_computer_control: bool,
) -> Result<(), String> {
    if !allow_computer_control {
        return Err("Computer control is disabled. Enable \"Act on my PC\" in settings.".into());
    }

    let result = match provider.as_str() {
        "gemini" => run_agent_gemini(
            &app,
            &api_key,
            &request_id,
            &prompt,
            &context,
            &screenshot_mime,
            &screenshot_base64,
        )
        .await,
        _ => run_agent_openai(
            &app,
            &api_key,
            &request_id,
            &prompt,
            &context,
            &screenshot_mime,
            &screenshot_base64,
        )
        .await,
    };

    emit_done(&app, &request_id);
    result
}

async fn run_agent_openai(
    app: &AppHandle,
    api_key: &str,
    request_id: &str,
    prompt: &str,
    context: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<(), String> {
    let client = http_client();
    let tools = tools_schema_openai();

    let user_content = openai_user_multimodal(prompt, screenshot_mime, screenshot_base64);

    let mut messages = vec![
        json!({"role": "system", "content": agent_system_prompt() + "\n\nScreen context (text):\n---\n" + context + "\n---"}),
        json!({"role": "user", "content": user_content}),
    ];

    for _step in 0..MAX_AGENT_STEPS {
        let body = json!({
            "model": "gpt-4o",
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "max_tokens": 2048,
        });

        let resp = client
            .post("https://api.openai.com/v1/chat/completions")
            .header("Authorization", format!("Bearer {}", api_key))
            .json(&body)
            .send()
            .await
            .map_err(|e| format!("OpenAI request failed: {}", e))?;

        let status = resp.status();
        let text = resp.text().await.map_err(|e| e.to_string())?;
        if !status.is_success() {
            return Err(format!("OpenAI error ({}): {}", status, &text[..text.len().min(400)]));
        }

        let json: Value = serde_json::from_str(&text).map_err(|e| format!("Parse: {}", e))?;
        let choice = json["choices"][0]["message"].clone();

        if let Some(content) = choice["content"].as_str() {
            if !content.is_empty() {
                emit_token(app, request_id, content);
            }
        }

        let tool_calls: Vec<Value> = choice["tool_calls"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        if tool_calls.is_empty() {
            break;
        }

        messages.push(choice);

        for tc in &tool_calls {
            let id = tc["id"].as_str().unwrap_or("").to_string();
            let name = tc["function"]["name"].as_str().unwrap_or("").to_string();
            let args_str = tc["function"]["arguments"].as_str().unwrap_or("{}");
            let args: Value = serde_json::from_str(args_str).unwrap_or(json!({}));
            emit_step(
                app,
                request_id,
                &name,
                &args_str.chars().take(200).collect::<String>(),
            );
            let out = desktop_tools::execute_tool(app, &name, &args).await;
            let out_str = serde_json::to_string(&out).unwrap_or_else(|_| "{}".into());
            messages.push(json!({
                "role": "tool",
                "tool_call_id": id,
                "content": out_str,
            }));
        }
    }

    Ok(())
}

fn openai_user_multimodal(
    prompt: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Value {
    if let (Some(mime), Some(b64)) = (screenshot_mime, screenshot_base64) {
        if !mime.is_empty() && !b64.is_empty() {
            return json!([
                { "type": "text", "text": prompt },
                {
                    "type": "image_url",
                    "image_url": { "url": format!("data:{};base64,{}", mime, b64) }
                }
            ]);
        }
    }
    Value::String(prompt.to_string())
}

async fn run_agent_gemini(
    app: &AppHandle,
    api_key: &str,
    request_id: &str,
    prompt: &str,
    context: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<(), String> {
    let client = http_client();
    let url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent";

    let mut contents: Vec<Value> =
        vec![gemini_user_turn(prompt, context, screenshot_mime, screenshot_base64)];

    for _step in 0..MAX_AGENT_STEPS {
        let body = json!({
            "contents": contents,
            "tools": [ gemini_tool_declarations() ],
            "toolConfig": { "functionCallingConfig": { "mode": "AUTO" } }
        });

        let resp = client
            .post(url)
            .header("x-goog-api-key", api_key)
            .header("Content-Type", "application/json")
            .json(&body)
            .send()
            .await
            .map_err(|e| format!("Gemini request failed: {}", e))?;

        let status = resp.status();
        let text = resp.text().await.map_err(|e| e.to_string())?;
        if !status.is_success() {
            return Err(format!(
                "Gemini error ({}): {}",
                status,
                &text[..text.len().min(400)]
            ));
        }

        let json: Value = serde_json::from_str(&text).map_err(|e| format!("Parse: {}", e))?;
        let cand = json["candidates"]
            .as_array()
            .and_then(|a| a.first())
            .ok_or_else(|| "No candidates from Gemini".to_string())?;
        let parts = cand["content"]["parts"]
            .as_array()
            .cloned()
            .unwrap_or_default();

        let mut model_parts: Vec<Value> = Vec::new();
        let mut function_calls: Vec<(String, Value)> = Vec::new();

        for p in &parts {
            if let Some(t) = p.get("text").and_then(|x| x.as_str()) {
                if !t.is_empty() {
                    emit_token(app, request_id, t);
                }
            }
            if let Some(fc) = p.get("functionCall") {
                let name = fc["name"].as_str().unwrap_or("").to_string();
                let args = fc.get("args").cloned().unwrap_or(json!({}));
                function_calls.push((name, args));
            }
            model_parts.push(p.clone());
        }

        contents.push(json!({ "role": "model", "parts": model_parts }));

        if function_calls.is_empty() {
            break;
        }

        let mut response_parts = Vec::new();
        for (name, args) in &function_calls {
            let args_preview = args.to_string().chars().take(200).collect::<String>();
            emit_step(app, request_id, name, &args_preview);
            let out = desktop_tools::execute_tool(app, name, args).await;
            response_parts.push(json!({
                "functionResponse": {
                    "name": name,
                    "response": out,
                }
            }));
        }

        contents.push(json!({ "role": "user", "parts": response_parts }));
    }

    Ok(())
}

fn gemini_user_turn(
    prompt: &str,
    context: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Value {
    let mut parts = vec![json!({
        "text": format!(
            "{}\n\nScreen context (text):\n---\n{}\n---\n\nUser request:\n{}",
            agent_system_prompt(),
            context,
            prompt
        )
    })];

    if let (Some(mime), Some(b64)) = (screenshot_mime, screenshot_base64) {
        if !mime.is_empty() && !b64.is_empty() {
            parts.push(json!({
                "inline_data": { "mime_type": mime, "data": b64 }
            }));
        }
    }

    json!({ "role": "user", "parts": parts })
}

#[tauri::command]
pub async fn run_agent_task_cmd(
    app: AppHandle,
    api_key: String,
    provider: String,
    request_id: String,
    prompt: String,
    context: String,
    screenshot_mime: Option<String>,
    screenshot_base64: Option<String>,
    allow_computer_control: bool,
) -> Result<(), String> {
    run_agent_task(
        app,
        api_key,
        provider,
        request_id,
        prompt,
        context,
        screenshot_mime,
        screenshot_base64,
        allow_computer_control,
    )
    .await
}
