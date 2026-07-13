import os


def list_files(directory, output_file="file_list.txt"):
    """Recursively list all files in directory, writing to output_file.
    Resumes from where it left off if interrupted."""
    directory = os.path.abspath(directory)

    seen = set()
    if os.path.exists(output_file):
        with open(output_file, "r", encoding="utf-8") as f:
            for line in f:
                seen.add(line.rstrip("\n"))

    with open(output_file, "a", encoding="utf-8") as f:
        for root, _, files in os.walk(directory):
            for name in files:
                filepath = os.path.join(root, name)
                if filepath not in seen:
                    f.write(filepath + "\n")
                    f.flush()

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Recursively list all files in a directory.")
    parser.add_argument("directory", help="Directory to list files from.")
    parser.add_argument("--output", default="file_list.txt", help="Output file to write the list of files.")
    args = parser.parse_args()

    list_files(args.directory, args.output)