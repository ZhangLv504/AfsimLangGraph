"""从 AFSIM PDF 抽取指定页文本与图片，输出到可配置的 references 目录。"""

import argparse
import os
from pathlib import Path


def main() -> None:
    script_dir = Path(__file__).resolve().parent
    default_references = Path(os.getenv("AFSIM_REFERENCES_DIR", script_dir.parent / "references"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", default=os.getenv("AFSIM_REFERENCE_PDF"))
    parser.add_argument("--start-page", type=int, required=True)
    parser.add_argument("--end-page", type=int, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--images-dir", type=Path)
    args = parser.parse_args()
    if not args.pdf:
        parser.error("请用 --pdf 或 AFSIM_REFERENCE_PDF 指定参考手册 PDF")
    if args.start_page < 1 or args.end_page < args.start_page:
        parser.error("页码范围必须满足 1 <= start-page <= end-page")

    import fitz

    pdf_path = Path(args.pdf).expanduser().resolve()
    out_file = args.out or default_references / f"extracted_{args.start_page}_{args.end_page}.txt"
    img_dir = args.images_dir or default_references / (
        f"extracted_images_{args.start_page}_{args.end_page}"
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)
    img_dir.mkdir(parents=True, exist_ok=True)

    with fitz.open(pdf_path) as doc, out_file.open("w", encoding="utf-8") as outf:
        for pno in range(args.start_page - 1, args.end_page):
            page = doc.load_page(pno)
            text = page.get_text("text")
            outf.write(f"=== Page {pno + 1} ===\n")
            if text.strip():
                outf.write(text + "\n")
            for img_index, img in enumerate(page.get_images(full=True), start=1):
                base_image = doc.extract_image(img[0])
                img_name = img_dir / f"page{pno + 1}_img{img_index}.{base_image.get('ext', 'png')}"
                img_name.write_bytes(base_image["image"])
                outf.write(f"[IMAGE: {img_name}]\n")
            outf.write("\n")

    print("Extraction complete ->", out_file)


if __name__ == "__main__":
    main()
