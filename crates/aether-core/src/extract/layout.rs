//! Reading order and paragraph building: columns, tables, captions, hyphenation.

use super::Line;


fn h_overlap(a: &Line, b_left: f32, b_right: f32) -> f32 {
    (a.rect.right().min(b_right) - a.rect.x.max(b_left)).max(0.0)
}

fn median_height(lines: &[Line]) -> f32 {
    let mut h: Vec<f32> = lines.iter().map(|l| l.rect.h).filter(|h| *h > 0.0).collect();
    if h.is_empty() {
        return 16.0;
    }
    h.sort_by(|a, b| a.partial_cmp(b).unwrap());
    h[h.len() / 2]
}

/// Orders OCR lines the way a person reads: columns left to right, each top to bottom;
/// tables (cells aligned in rows) row by row.
pub fn reading_order(mut lines: Vec<Line>) -> Vec<Line> {
    if lines.len() < 2 {
        return lines;
    }
    lines.sort_by(|a, b| a.rect.y.partial_cmp(&b.rect.y).unwrap());
    // Group lines into columns by horizontal overlap.
    let mut cols: Vec<(f32, f32, Vec<Line>)> = Vec::new();
    for line in lines {
        let slot = cols.iter().position(|(l, r, _)| {
            let ov = h_overlap(&line, *l, *r);
            ov >= 0.5 * line.rect.w.min(*r - *l)
        });
        match slot {
            Some(i) => {
                let c = &mut cols[i];
                c.0 = c.0.min(line.rect.x);
                c.1 = c.1.max(line.rect.right());
                c.2.push(line);
            }
            None => cols.push((line.rect.x, line.rect.right(), vec![line])),
        }
    }
    if cols.len() == 1 {
        return cols.pop().unwrap().2;
    }
    let all: Vec<Line> = cols.iter().flat_map(|c| c.2.iter().cloned()).collect();
    let mh = median_height(&all);
    // Table test: do lines in different columns sit on the same rows?
    let mut aligned = 0;
    for line in &all {
        let partner = all.iter().any(|o| {
            !std::ptr::eq(o, line) && (o.rect.cy() - line.rect.cy()).abs() < 0.35 * mh && (o.rect.x - line.rect.x).abs() > mh
        });
        if partner {
            aligned += 1;
        }
    }
    if aligned as f32 / all.len() as f32 > 0.6 {
        let mut rows = all;
        rows.sort_by(|a, b| {
            let same_row = (a.rect.cy() - b.rect.cy()).abs() < 0.35 * mh;
            if same_row { a.rect.x.partial_cmp(&b.rect.x).unwrap() } else { a.rect.y.partial_cmp(&b.rect.y).unwrap() }
        });
        return rows;
    }
    cols.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
    cols.into_iter().flat_map(|c| c.2).collect()
}

/// Splits ordered OCR lines into paragraphs by vertical gaps and column jumps.
pub fn paragraphs(lines: &[Line]) -> Vec<Vec<Line>> {
    let mh = median_height(lines);
    let mut out: Vec<Vec<Line>> = Vec::new();
    for line in lines {
        let new_para = match out.last().and_then(|p| p.last()) {
            None => true,
            Some(prev) => {
                let gap = line.rect.y - prev.rect.bottom();
                let jumped_column = line.rect.y < prev.rect.y - mh;
                gap > 0.8 * mh || jumped_column || line.source != prev.source
            }
        };
        if new_para {
            out.push(vec![line.clone()]);
        } else {
            out.last_mut().unwrap().push(line.clone());
        }
    }
    out
}

/// Joins OCR lines: lines of a paragraph with spaces (re-joining hyphenated words),
/// paragraphs with a blank line.
pub fn join_ocr(lines: &[Line]) -> String {
    paragraphs(lines)
        .iter()
        .map(|para| {
            let mut s = String::new();
            for l in para {
                let t = l.text.trim();
                if s.ends_with('-') && t.chars().next().map(|c| c.is_lowercase()).unwrap_or(false) {
                    s.pop();
                    s.push_str(t);
                } else {
                    if !s.is_empty() {
                        s.push(' ');
                    }
                    s.push_str(t);
                }
            }
            s
        })
        .collect::<Vec<_>>()
        .join("\n\n")
}

/// The OCR paragraph containing (or nearest to) a point.
pub fn paragraph_at(lines: &[Line], point: (f32, f32)) -> Vec<Line> {
    let ordered = reading_order(lines.to_vec());
    let paras = paragraphs(&ordered);
    let dist = |l: &Line| {
        let dx = (l.rect.x - point.0).max(point.0 - l.rect.right()).max(0.0);
        let dy = (l.rect.y - point.1).max(point.1 - l.rect.bottom()).max(0.0);
        dx * dx + dy * dy
    };
    paras
        .into_iter()
        .min_by(|a, b| {
            let da = a.iter().map(dist).fold(f32::MAX, f32::min);
            let db = b.iter().map(dist).fold(f32::MAX, f32::min);
            da.partial_cmp(&db).unwrap()
        })
        .unwrap_or_default()
}

/// From the paragraph at a point to the end of the visible text (Shift-click).
pub fn from_paragraph_to_end(lines: &[Line], point: (f32, f32)) -> Vec<Line> {
    let first = paragraph_at(lines, point);
    let Some(start) = first.first() else { return first };
    let ordered = reading_order(lines.to_vec());
    let i = ordered.iter().position(|l| l.rect == start.rect && l.text == start.text).unwrap_or(0);
    ordered[i..].to_vec()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::extract::Source;
    use crate::extract::Rect;

    fn l(x: f32, y: f32, w: f32, t: &str) -> Line {
        Line { rect: Rect { x, y, w, h: 20.0 }, text: t.into(), source: Source::Ocr }
    }

    #[test]
    fn two_columns_read_left_then_right() {
        let lines = vec![
            l(0.0, 0.0, 300.0, "left one"),
            l(400.0, 0.0, 300.0, "right one"),
            l(0.0, 24.0, 300.0, "left two"),
            l(400.0, 24.0, 300.0, "right two"),
            l(0.0, 48.0, 300.0, "left three"),
            l(400.0, 60.0, 300.0, "right three"),
            l(0.0, 72.0, 300.0, "left four"),
        ];
        // Columns are mostly not row-aligned in real text; make right column offset.
        let mut lines = lines;
        lines[1].rect.y = 10.0;
        lines[3].rect.y = 34.0;
        let order: Vec<_> = reading_order(lines).into_iter().map(|l| l.text).collect();
        assert_eq!(order, ["left one", "left two", "left three", "left four", "right one", "right two", "right three"]);
    }

    #[test]
    fn tables_read_row_by_row() {
        let lines = vec![
            l(0.0, 0.0, 100.0, "Name"),
            l(300.0, 0.0, 100.0, "Price"),
            l(0.0, 30.0, 100.0, "Apple"),
            l(300.0, 30.0, 100.0, "1.20"),
            l(0.0, 60.0, 100.0, "Pear"),
            l(300.0, 60.0, 100.0, "0.90"),
        ];
        let order: Vec<_> = reading_order(lines).into_iter().map(|l| l.text).collect();
        assert_eq!(order, ["Name", "Price", "Apple", "1.20", "Pear", "0.90"]);
    }

    #[test]
    fn joins_hyphenated_words_and_splits_paragraphs() {
        let lines = vec![
            l(0.0, 0.0, 300.0, "Aether reads exam-"),
            l(0.0, 22.0, 300.0, "ples aloud."),
            l(0.0, 80.0, 300.0, "New paragraph."),
        ];
        assert_eq!(join_ocr(&lines), "Aether reads examples aloud.\n\nNew paragraph.");
    }

    #[test]
    fn finds_paragraph_under_point() {
        let lines = vec![l(0.0, 0.0, 300.0, "First para."), l(0.0, 80.0, 300.0, "Second para."), l(0.0, 102.0, 300.0, "continues.")];
        let p = paragraph_at(&lines, (50.0, 110.0));
        assert_eq!(join_ocr(&p), "Second para. continues.");
    }
}
