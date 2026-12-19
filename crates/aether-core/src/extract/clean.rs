//! Text clean-up before speech: invisible characters, ligatures, hyphenation, bullets, URLs.
//! Numbers, dates and units are left to OpenVox's own normaliser.

pub fn tidy(input: &str) -> String {
    let mut s: String = input
        .chars()
        .filter(|c| !matches!(c, '\u{00AD}' | '\u{200B}' | '\u{200C}' | '\u{200D}' | '\u{FEFF}' | '\u{FFFC}'))
        .collect();
    for (from, to) in [("\u{FB00}", "ff"), ("\u{FB01}", "fi"), ("\u{FB02}", "fl"), ("\u{FB03}", "ffi"), ("\u{FB04}", "ffl")] {
        s = s.replace(from, to);
    }
    s = s.replace("\r\n", "\n").replace('\r', "\n").replace('\u{00A0}', " ").replace('\t', " ");

    // Per line: trim, drop bullets, shorten URLs.
    let lines: Vec<String> = s
        .split('\n')
        .map(|line| {
            let mut t = line.trim();
            for bullet in ["•", "▪", "◦", "‣", "●", "■", "–", "·"] {
                if let Some(rest) = t.strip_prefix(bullet) {
                    t = rest.trim_start();
                    break;
                }
            }
            t.split(' ').filter(|w| !w.is_empty()).map(speakable_word).collect::<Vec<_>>().join(" ")
        })
        .collect();

    // Re-join words hyphenated across a line break ("exam-\nple" -> "example").
    let mut out = String::new();
    for line in lines {
        if out.ends_with('-') && line.chars().next().map(|c| c.is_lowercase()).unwrap_or(false) {
            out.pop();
            out.push_str(&line);
        } else {
            if !out.is_empty() {
                out.push('\n');
            }
            out.push_str(&line);
        }
    }
    // At most one blank line between paragraphs.
    while out.contains("\n\n\n") {
        out = out.replace("\n\n\n", "\n\n");
    }
    out.trim().to_string()
}

/// Turns a URL into something worth hearing: "https://www.example.com/a/b?c" -> "example.com".
fn speakable_word(word: &str) -> String {
    let lower = word.to_ascii_lowercase();
    let rest = if let Some(r) = lower.strip_prefix("https://") {
        r
    } else if let Some(r) = lower.strip_prefix("http://") {
        r
    } else if lower.starts_with("www.") && lower.len() > 6 {
        &lower[..]
    } else {
        return word.to_string();
    };
    let host = rest.split(['/', '?', '#']).next().unwrap_or(rest);
    let host = host.strip_prefix("www.").unwrap_or(host);
    let trailing: String = word.chars().rev().take_while(|c| matches!(c, '.' | ',' | ')' | ';' | ':')).collect();
    format!("{host}{}", trailing.chars().rev().collect::<String>())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn removes_invisible_characters_and_ligatures() {
        assert_eq!(tidy("e\u{FB03}cient\u{00AD} co\u{200B}de"), "efficient code");
    }

    #[test]
    fn rejoins_hyphenation_and_limits_blank_lines() {
        assert_eq!(tidy("exam-\nple\n\n\n\nnext"), "example\n\nnext");
        assert_eq!(tidy("well-\nKnown"), "well-\nKnown", "capitalised next line is not a split word");
    }

    #[test]
    fn shortens_urls_and_drops_bullets() {
        assert_eq!(tidy("See https://www.example.com/docs/page?x=1."), "See example.com.");
        assert_eq!(tidy("• first\n• second"), "first\nsecond");
    }

    #[test]
    fn collapses_spaces() {
        assert_eq!(tidy("  many   spaces\there  "), "many spaces here");
    }
}
