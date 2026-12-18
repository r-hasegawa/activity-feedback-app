"""アプリの起動: venv/bin/python main.py

ビルドしたアプリの確かめ (画面は出さない): FeedbackApp --self-check [出力フォルダ]
"""
import sys

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--self-check":
        from feedback_app.selfcheck import run
        sys.exit(run(sys.argv[2]))
    from feedback_app.gui import main
    main()
