"""Save the IPROG token in macOS Keychain or Windows DPAPI; sends no SMS."""
import getpass
from pathlib import Path
import sys
import warnings
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.sms_config import save_token
from core.sms_sender import check_token


if __name__ == '__main__':
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            token = getpass.getpass('IPROG API token (hidden): ')
        valid, message = check_token(token)
        if not valid:
            print(message+' The existing saved token was not replaced.',file=sys.stderr)
            sys.exit(1)
        save_token(token)
        storage = 'macOS Keychain' if sys.platform == 'darwin' else 'Windows DPAPI'
        print(f'IPROG token saved in {storage}. Restart CBVMS to activate SMS. No SMS was sent by setup.')
        print('Once CBVMS starts, pending unsent alerts may also be sent.')
    except (Exception,KeyboardInterrupt):
        print('SMS setup not completed. Use an interactive Terminal or PowerShell, and check access to your OS secret store.',file=sys.stderr)
        sys.exit(1)
