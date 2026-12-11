//! Outlines of sets of triangles, as flatface/converter._region_loops finds them. Integer work only, so the
//! answer is the one the Python function gives, loop for loop and vertex for vertex: edges are kept in the order
//! they are first met, and loops start where Python's dictionaries, which keep insertion order, would start them.

use std::collections::{HashMap, HashSet};

use numpy::ndarray::ArrayView2;

/// Consistently directed boundary loops of the triangles `ids` of `faces`, or None when the outline is
/// ambiguous (an edge shared the same way twice or by three triangles, a vertex where the outline branches,
/// or fewer than three boundary edges). Err holds the first id that is not a row of `faces`.
pub fn region_loops(faces: &ArrayView2<'_, i64>, ids: &[i64]) -> Result<Option<Vec<Vec<i64>>>, i64> {
    let rows = faces.nrows() as i64;
    let mut index: HashMap<(i64, i64), usize> = HashMap::with_capacity(ids.len() * 3);
    let mut entries: Vec<Option<(i64, i64)>> = Vec::with_capacity(ids.len() * 3);
    for &id in ids {
        if id < 0 || id >= rows {
            return Err(id);
        }
        let row = id as usize;
        let (a, b, c) = (faces[[row, 0]], faces[[row, 1]], faces[[row, 2]]);
        for (u, v) in [(a, b), (b, c), (c, a)] {
            let key = (u.min(v), u.max(v));
            match index.get(&key) {
                Some(&k) => {
                    if entries[k] != Some((v, u)) {
                        return Ok(None); // overlapping triangles or a non-manifold edge
                    }
                    entries[k] = None;
                }
                None => {
                    index.insert(key, entries.len());
                    entries.push(Some((u, v)));
                }
            }
        }
    }
    let boundary: Vec<(i64, i64)> = entries.iter().filter_map(|edge| *edge).collect();
    if boundary.len() < 3 {
        return Ok(None);
    }
    let mut next: HashMap<i64, i64> = HashMap::with_capacity(boundary.len());
    let mut starts: Vec<i64> = Vec::with_capacity(boundary.len());
    let mut arrivals: HashMap<i64, usize> = HashMap::with_capacity(boundary.len());
    for &(u, v) in &boundary {
        if next.contains_key(&u) {
            return Ok(None); // branching vertex / bow tie
        }
        next.insert(u, v);
        starts.push(u);
        *arrivals.entry(v).or_insert(0) += 1;
    }
    if next.len() != arrivals.len() || arrivals.values().any(|&count| count != 1) || next.keys().any(|u| !arrivals.contains_key(u)) {
        return Ok(None);
    }
    let mut loops = Vec::new();
    let mut seen: HashSet<i64> = HashSet::with_capacity(boundary.len());
    for &start in &starts {
        if seen.contains(&start) {
            continue;
        }
        let mut current = start;
        let mut outline = Vec::new();
        while !seen.contains(&current) {
            seen.insert(current);
            outline.push(current);
            current = next[&current];
        }
        if current != start || outline.len() < 3 {
            return Ok(None);
        }
        loops.push(outline);
    }
    Ok(Some(loops))
}
