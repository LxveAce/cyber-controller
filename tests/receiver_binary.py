import os


def binary(folder, name="rtl_test"):
    folder.mkdir(exist_ok=True)
    path = folder / (name + ".exe" if os.name == "nt" else name)
    path.write_bytes(b"#!wrapper")
    path.chmod(0o700)
    return path
