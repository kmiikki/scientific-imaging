"""Common camera terminal output options and hardware-lazy Pi logging."""
import logging
import os


def add_output_arguments(parser, *, verbose_help='show resolved settings, modes and timing details'):
    parser.add_argument('-v', '--verbose', action='store_true', help=verbose_help)
    parser.add_argument('--debug', action='store_true',
                        help='include verbose output, backend diagnostics and tracebacks')


def resolve_output_level(args):
    args.verbose = args.verbose or args.debug
    return args


def configure_pi_logging(debug=False, *, libcamera_level=None):
    """Call before any Picamera2/libcamera discovery, construction or import."""
    if libcamera_level is not None:
        os.environ['LIBCAMERA_LOG_LEVELS'] = f'*:{libcamera_level}'
    elif debug:
        os.environ['LIBCAMERA_LOG_LEVELS'] = '*:DEBUG'
    else:
        os.environ.setdefault('LIBCAMERA_LOG_LEVELS', '*:WARN')

    logger = logging.getLogger('picamera2')
    logger.setLevel(logging.DEBUG if debug else logging.WARNING)
    if debug and not logger.hasHandlers():
        logger.addHandler(logging.StreamHandler())
