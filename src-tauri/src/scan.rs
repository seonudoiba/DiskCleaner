//! Parallel folder scan into a tree (an arena of nodes, index 0 is the root).

use crate::rules::{self, CLOUD_ONLY_MASK};
use rayon::prelude::*;
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::fs;
use std::os::windows::fs::MetadataExt;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

pub const TOP_FILES_PER_DIR: usize = 40;
pub const BIG_FILE_MIN: u64 = 1024 * 1024;

pub fn secs(t: std::io::Result<SystemTime>) -> f64 {
    t.ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

#[derive(Debug, Clone)]
pub struct Node {
    pub path: String,
    pub name: String,
    pub parent: Option<usize>,
    pub children: Vec<usize>,
    pub files_size: u64,
    pub files_count: u64,
    pub top_files: Vec<(u64, String)>, // largest first
    pub size: u64,
    pub file_total: u64,
    pub dir_total: u64,
    pub cloud_bytes: u64,
    pub errors: u64,
    pub denied_self: bool,
    pub is_link: bool,
    pub mtime: f64,
    pub removed: bool,
}

#[derive(Debug, Clone)]
pub struct BigFile {
    pub path: String,
    pub name: String,
    pub size: u64,
    pub mtime: f64,
    pub node: usize,
}

#[derive(Default)]
pub struct Stats {
    pub folders: AtomicU64,
    pub files: AtomicU64,
    pub bytes: AtomicU64,
    pub current: Mutex<String>,
}

pub struct Tree {
    pub nodes: Vec<Node>,
}

/// What one folder held, before it goes into the arena.
struct Raw {
    path: String,
    name: String,
    is_link: bool,
    mtime: f64,
    files_size: u64,
    files_count: u64,
    cloud: u64,
    errors: u64,
    denied: bool,
    top: Vec<(u64, String)>,
    bigs: Vec<(String, String, u64, f64)>,
    kids: Vec<Raw>,
}

struct Ctx<'a> {
    cancel: &'a AtomicBool,
    stats: &'a Stats,
}

fn scan_dir(path: String, name: String, mtime: f64, ctx: &Ctx) -> Raw {
    let mut raw = Raw { path, name, is_link: false, mtime, files_size: 0, files_count: 0, cloud: 0, errors: 0,
                        denied: false, top: vec![], bigs: vec![], kids: vec![] };
    let mut subdirs: Vec<(String, String, f64)> = Vec::new();
    let mut heap: BinaryHeap<Reverse<(u64, String)>> = BinaryHeap::new();
    match fs::read_dir(&raw.path) {
        Err(_) => {
            raw.denied = true;
            raw.errors += 1;
        }
        Ok(rd) => {
            for entry in rd {
                if ctx.cancel.load(Ordering::Relaxed) {
                    break;
                }
                let Ok(entry) = entry else { raw.errors += 1; continue };
                let Ok(md) = entry.metadata() else { raw.errors += 1; continue };
                let name = entry.file_name().to_string_lossy().to_string();
                let child = rules::join(&raw.path, &name);
                let is_dir_attr = md.file_attributes() & 0x10 != 0;
                if rules::is_link(&md) {
                    if is_dir_attr {
                        raw.kids.push(Raw { path: child, name, is_link: true, mtime: secs(md.modified()),
                                            files_size: 0, files_count: 0, cloud: 0, errors: 0, denied: false,
                                            top: vec![], bigs: vec![], kids: vec![] });
                    }
                    continue; // links are listed, never followed or counted
                }
                if md.is_dir() {
                    subdirs.push((child, name, secs(md.modified())));
                    continue;
                }
                let mut size = md.len();
                if md.file_attributes() & CLOUD_ONLY_MASK != 0 {
                    raw.cloud += size;
                    size = 0;
                }
                raw.files_count += 1;
                raw.files_size += size;
                if size >= BIG_FILE_MIN {
                    raw.bigs.push((child, name.clone(), size, secs(md.modified())));
                }
                if heap.len() < TOP_FILES_PER_DIR {
                    heap.push(Reverse((size, name)));
                } else if heap.peek().is_some_and(|Reverse((s, _))| size > *s) {
                    heap.pop();
                    heap.push(Reverse((size, name)));
                }
            }
        }
    }
    let mut top: Vec<(u64, String)> = heap.into_iter().map(|Reverse(x)| x).collect();
    top.sort_by(|a, b| b.cmp(a));
    raw.top = top;
    ctx.stats.folders.fetch_add(1, Ordering::Relaxed);
    ctx.stats.files.fetch_add(raw.files_count, Ordering::Relaxed);
    ctx.stats.bytes.fetch_add(raw.files_size, Ordering::Relaxed);
    if let Ok(mut c) = ctx.stats.current.try_lock() {
        c.clone_from(&raw.path);
    }
    if !ctx.cancel.load(Ordering::Relaxed) {
        let scanned: Vec<Raw> = subdirs.into_par_iter().map(|(p, n, m)| scan_dir(p, n, m, ctx)).collect();
        raw.kids.extend(scanned);
    }
    raw
}

/// Scan `root`. Blocks until done or cancelled. Returns the tree and every file
/// of BIG_FILE_MIN or more.
pub fn scan(root: &str, cancel: &AtomicBool, stats: &Stats) -> (Tree, Vec<BigFile>) {
    let mtime = secs(fs::metadata(root).and_then(|m| m.modified()));
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(std::thread::available_parallelism().map(|n| n.get().clamp(4, 16)).unwrap_or(8))
        .stack_size(16 * 1024 * 1024)
        .build()
        .expect("thread pool");
    let ctx = Ctx { cancel, stats };
    let raw = pool.install(|| scan_dir(root.to_string(), root.to_string(), mtime, &ctx));

    // flatten into the arena (iteratively: folder trees can be very deep)
    let mut nodes: Vec<Node> = Vec::new();
    let mut big = Vec::new();
    let mut stack: Vec<(Raw, Option<usize>)> = vec![(raw, None)];
    while let Some((r, parent)) = stack.pop() {
        let idx = nodes.len();
        nodes.push(Node {
            path: r.path, name: r.name, parent, children: vec![], files_size: r.files_size,
            files_count: r.files_count, top_files: r.top, size: 0, file_total: 0, dir_total: 0,
            cloud_bytes: r.cloud, errors: r.errors, denied_self: r.denied, is_link: r.is_link,
            mtime: r.mtime, removed: false,
        });
        if let Some(p) = parent {
            nodes[p].children.push(idx);
        }
        for (path, name, size, mtime) in r.bigs {
            big.push(BigFile { path, name, size, mtime, node: idx });
        }
        for k in r.kids {
            stack.push((k, Some(idx)));
        }
    }
    let mut tree = Tree { nodes };
    tree.compute_totals();
    (tree, big)
}

impl Tree {
    /// Fill size / file_total / dir_total / errors bottom-up, sort children by size.
    pub fn compute_totals(&mut self) {
        // children always have a higher index than their parent
        for i in (0..self.nodes.len()).rev() {
            let kids = std::mem::take(&mut self.nodes[i].children);
            let (mut size, mut files, mut dirs) = (self.nodes[i].files_size, self.nodes[i].files_count, 0);
            let (mut errs, mut cloud) = (self.nodes[i].errors, self.nodes[i].cloud_bytes);
            for &k in &kids {
                let c = &self.nodes[k];
                size += c.size;
                files += c.file_total;
                dirs += 1 + c.dir_total;
                errs += c.errors;
                cloud += c.cloud_bytes;
            }
            let mut kids = kids;
            kids.sort_by(|a, b| self.nodes[*b].size.cmp(&self.nodes[*a].size));
            let n = &mut self.nodes[i];
            n.children = kids;
            n.size = size;
            n.file_total = files;
            n.dir_total = dirs;
            n.errors = errs;
            n.cloud_bytes = cloud;
        }
    }

    pub fn root(&self) -> &Node {
        &self.nodes[0]
    }

    /// (count, bytes) of files not in top_files.
    pub fn other_files(&self, i: usize) -> (u64, u64) {
        let n = &self.nodes[i];
        let shown: u64 = n.top_files.iter().map(|x| x.0).sum();
        (n.files_count.saturating_sub(n.top_files.len() as u64), n.files_size.saturating_sub(shown))
    }

    fn add_up(&mut self, from: Option<usize>, size: u64, files: u64, dirs: u64, cloud: u64, errs: u64) {
        let mut a = from;
        while let Some(i) = a {
            let n = &mut self.nodes[i];
            n.size = n.size.saturating_sub(size);
            n.file_total = n.file_total.saturating_sub(files);
            n.dir_total = n.dir_total.saturating_sub(dirs);
            n.cloud_bytes = n.cloud_bytes.saturating_sub(cloud);
            n.errors = n.errors.saturating_sub(errs);
            a = n.parent;
        }
    }

    /// Remove a deleted folder and fix the totals above it.
    pub fn detach(&mut self, i: usize) {
        let Some(p) = self.nodes[i].parent else { return };
        let (size, files, dirs, cloud, errs) = {
            let n = &self.nodes[i];
            (n.size, n.file_total, 1 + n.dir_total, n.cloud_bytes, n.errors)
        };
        self.nodes[p].children.retain(|&c| c != i);
        self.nodes[i].removed = true;
        self.nodes[i].parent = None;
        self.add_up(Some(p), size, files, dirs, cloud, errs);
    }

    /// Remove a deleted file and fix the totals above it.
    pub fn remove_file(&mut self, i: usize, name: &str, size: u64) {
        let n = &mut self.nodes[i];
        n.top_files.retain(|x| x.1 != name);
        n.files_count = n.files_count.saturating_sub(1);
        n.files_size = n.files_size.saturating_sub(size);
        self.add_up(Some(i), size, 1, 0, 0, 0);
    }

    /// Where `path` is in the tree: Dir(node) or File(parent node, name).
    pub fn find(&self, path: &str) -> Option<Found> {
        let target = rules::norm_win(path);
        let base = rules::norm_win(&self.root().path);
        if target == base {
            return Some(Found::Dir(0));
        }
        let prefix = if base.ends_with('\\') { base.clone() } else { format!("{base}\\") };
        let rest = target.strip_prefix(&prefix)?;
        let parts: Vec<&str> = rest.split('\\').filter(|p| !p.is_empty()).collect();
        let mut node = 0;
        for (k, part) in parts.iter().enumerate() {
            let next = self.nodes[node].children.iter().copied().find(|&c| self.nodes[c].name.to_lowercase() == *part);
            match next {
                Some(c) => node = c,
                None if k == parts.len() - 1 => return Some(Found::File(node, rules::file_name(path))),
                None => return None,
            }
        }
        Some(Found::Dir(node))
    }

    /// Folders with one of `names`, not looking inside a match; largest first.
    pub fn find_named(&self, names: &[&str]) -> Vec<usize> {
        let mut found = Vec::new();
        let mut stack = vec![0usize];
        while let Some(i) = stack.pop() {
            if i != 0 && names.contains(&self.nodes[i].name.to_lowercase().as_str()) {
                found.push(i);
                continue;
            }
            stack.extend(self.nodes[i].children.iter().copied());
        }
        found.sort_by(|a, b| self.nodes[*b].size.cmp(&self.nodes[*a].size));
        found
    }
}

pub enum Found {
    Dir(usize),
    File(usize, String),
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    pub fn make_file(p: &Path, size: usize) {
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, vec![b'x'; size]).unwrap();
    }

    fn junction(target: &Path, link: &Path) {
        let ok = std::process::Command::new("cmd").args(["/c", "mklink", "/J"]).arg(link).arg(target)
            .output().unwrap().status.success();
        assert!(ok);
    }

    fn setup() -> tempfile::TempDir {
        let t = tempfile::tempdir().unwrap();
        let p = t.path();
        make_file(&p.join("big").join("a.bin"), 50_000);
        make_file(&p.join("big").join("b.bin"), 30_000);
        make_file(&p.join("big").join("inner").join("c.bin"), 20_000);
        make_file(&p.join("small").join("d.txt"), 100);
        make_file(&p.join("proj").join("node_modules").join("pkg").join("index.js"), 7_000);
        make_file(&p.join("proj").join("src").join("app.js"), 500);
        make_file(&p.join("root.txt"), 10);
        for i in 0..TOP_FILES_PER_DIR + 5 {
            make_file(&p.join("many").join(format!("f{i:03}.dat")), i + 1);
        }
        junction(&p.join("big"), &p.join("link_to_big"));
        t
    }

    fn run(p: &Path) -> (Tree, Vec<BigFile>) {
        scan(&p.to_string_lossy(), &AtomicBool::new(false), &Stats::default())
    }

    #[test]
    fn totals_links_and_sorting() {
        let t = setup();
        let (tree, _) = run(t.path());
        let n = (TOP_FILES_PER_DIR + 5) as u64;
        let many = n * (n + 1) / 2;
        let root = tree.root();
        assert_eq!(root.size, 50_000 + 30_000 + 20_000 + 100 + 7_000 + 500 + 10 + many);
        assert_eq!(root.file_total, 7 + n);
        let link = root.children.iter().map(|&c| &tree.nodes[c]).find(|c| c.name == "link_to_big").unwrap();
        assert!(link.is_link);
        assert_eq!(link.size, 0);
        let sizes: Vec<u64> = root.children.iter().map(|&c| tree.nodes[c].size).collect();
        let mut sorted = sizes.clone();
        sorted.sort_by(|a, b| b.cmp(a));
        assert_eq!(sizes, sorted);
        let big = &tree.nodes[root.children[0]];
        assert_eq!((big.name.as_str(), big.size, big.dir_total), ("big", 100_000, 1));
    }

    #[test]
    fn top_files_and_other() {
        let t = setup();
        let (tree, _) = run(t.path());
        let many = tree.root().children.iter().copied().find(|&c| tree.nodes[c].name == "many").unwrap();
        assert_eq!(tree.nodes[many].top_files.len(), TOP_FILES_PER_DIR);
        assert_eq!(tree.nodes[many].top_files[0], ((TOP_FILES_PER_DIR + 5) as u64, format!("f{:03}.dat", TOP_FILES_PER_DIR + 4)));
        assert_eq!(tree.other_files(many), (5, 1 + 2 + 3 + 4 + 5));
    }

    #[test]
    fn cancel_and_denied() {
        let t = setup();
        let (tree, _) = scan(&t.path().to_string_lossy(), &AtomicBool::new(true), &Stats::default());
        assert!(tree.root().size <= 10);
        let (tree, _) = run(&t.path().join("does-not-exist"));
        assert!(tree.root().denied_self);
        assert_eq!(tree.root().errors, 1);
    }

    #[test]
    fn detach_find_and_remove_file() {
        let t = setup();
        let (mut tree, _) = run(t.path());
        let before = tree.root().size;
        let big = tree.root().children[0];
        tree.detach(big);
        assert_eq!(tree.root().size, before - 100_000);
        assert!(!tree.root().children.contains(&big));
        match tree.find(&t.path().join("small").join("d.txt").to_string_lossy()) {
            Some(Found::File(n, name)) => {
                assert_eq!(name, "d.txt");
                tree.remove_file(n, "d.txt", 100);
                assert_eq!(tree.root().size, before - 100_100);
            }
            _ => panic!("file not found"),
        }
        assert!(matches!(tree.find(&t.path().join("proj").join("node_modules").to_string_lossy()), Some(Found::Dir(_))));
        assert!(tree.find(r"Z:\elsewhere").is_none());
        let dev = tree.find_named(&["node_modules"]);
        assert_eq!(dev.len(), 1);
        assert_eq!(tree.nodes[dev[0]].size, 7_000);
    }
}
