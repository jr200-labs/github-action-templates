fn greeting() -> &'static str {
    "ready"
}

fn main() {
    println!("{}", greeting());
}

#[test]
fn starts_ready() {
    assert_eq!(greeting(), "ready");
}
