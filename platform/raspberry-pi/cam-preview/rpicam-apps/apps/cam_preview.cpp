/* SPDX-License-Identifier: BSD-2-Clause */
/*
 * cam_preview.cpp - minimal native camera preview app.
 *
 * Stable v0.2.2 baseline:
 *   - quiet output by default
 *   - continuous preview by default
 *   - fullscreen preview by default
 *   - automatic build-tree preview plugin discovery when possible
 *
 * Do not do runtime stream/aspect reconfiguration here.
 */

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <initializer_list>
#include <string>
#include <sys/stat.h>
#include <vector>

#include <libcamera/base/span.h>
#include <libcamera/control_ids.h>

#include "core/options.hpp"
#include "core/rpicam_app.hpp"
#include "preview/preview.hpp"

static constexpr char VERSION[] = "0.2.4";

static bool starts_with(std::string const &text, std::string const &prefix)
{
	return text.rfind(prefix, 0) == 0;
}

static bool has_option(int argc, char *argv[], std::initializer_list<char const *> names)
{
	for (int i = 1; i < argc; i++)
	{
		std::string arg(argv[i]);

		for (char const *name : names)
		{
			std::string opt(name);

			if (arg == opt || starts_with(arg, opt + "="))
				return true;

			if (opt.size() == 2 && opt[0] == '-' && opt[1] != '-' &&
				starts_with(arg, opt) && arg.size() > opt.size())
				return true;
		}
	}

	return false;
}

static bool directory_exists(std::string const &path)
{
	struct stat st;
	return stat(path.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

static std::string dirname_of(std::string const &path)
{
	std::size_t pos = path.find_last_of('/');

	if (pos == std::string::npos)
		return ".";

	if (pos == 0)
		return "/";

	return path.substr(0, pos);
}

static void add_build_tree_preview_libs_if_available(std::vector<std::string> &args, int argc, char *argv[])
{
	if (has_option(argc, argv, { "--preview-libs" }))
		return;

	std::string app_dir = dirname_of(argv[0]);
	std::string candidate = app_dir + "/../preview";

	if (directory_exists(candidate))
	{
		args.emplace_back("--preview-libs");
		args.emplace_back(candidate);
	}
}

static std::vector<std::string> make_effective_args(int argc, char *argv[], bool debug)
{
	std::vector<std::string> args;

	args.emplace_back(argv[0]);

	add_build_tree_preview_libs_if_available(args, argc, argv);

	if (!has_option(argc, argv, { "-v", "--verbose" }))
	{
		args.emplace_back("-v");
		args.emplace_back(debug ? "2" : "1");
	}

	if (!has_option(argc, argv, { "-t", "--timeout" }))
	{
		args.emplace_back("-t");
		args.emplace_back("0");
	}

	if (!has_option(argc, argv, { "-f", "--fullscreen" }))
		args.emplace_back("-f");

	for (int i = 1; i < argc; i++)
		args.emplace_back(argv[i]);

	return args;
}

struct ExposureProfile
{
	int exposure_us;
	int fps;
};

struct CameraControlLimits
{
	int exposure_min_us = 1;
	int exposure_max_us = 1000000;
	int64_t frame_duration_min_us = 1;
	int64_t frame_duration_max_us = 1000000;
	bool have_exposure_limits = false;
	bool have_frame_duration_limits = false;
};

static constexpr int AUTO_EXPOSURE_INDEX = -1;

static int64_t frame_time_us_for_fps(double fps)
{
	if (fps <= 0.0)
		fps = 30.0;

	return static_cast<int64_t>(1000000.0 / fps + 0.5);
}

static CameraControlLimits read_camera_control_limits(RPiCamApp &app, Options const *options)
{
	CameraControlLimits limits;
	auto const &camera_controls = app.GetCameraControls();

	auto exp_ctrl = camera_controls.find(&libcamera::controls::ExposureTime);
	if (exp_ctrl != camera_controls.end())
	{
		limits.exposure_min_us = exp_ctrl->second.min().get<int>();
		limits.exposure_max_us = exp_ctrl->second.max().get<int>();
		limits.have_exposure_limits = true;
	}

	auto fd_ctrl = camera_controls.find(&libcamera::controls::FrameDurationLimits);
	if (fd_ctrl != camera_controls.end())
	{
		limits.frame_duration_min_us = fd_ctrl->second.min().get<int64_t>();
		limits.frame_duration_max_us = fd_ctrl->second.max().get<int64_t>();
		limits.have_frame_duration_limits = true;
	}

	if (options->Get().verbose >= 2)
	{
		std::fprintf(stderr,
					 "cam-preview: camera controls ExposureTime [%d..%d] us, FrameDurationLimits [%ld..%ld] us\n",
					 limits.exposure_min_us, limits.exposure_max_us,
					 static_cast<long>(limits.frame_duration_min_us),
					 static_cast<long>(limits.frame_duration_max_us));
		std::fflush(stderr);
	}

	return limits;
}

static void add_profile_unique(std::vector<ExposureProfile> &profiles, int exposure_us, int fps)
{
	if (exposure_us <= 0 || fps <= 0)
		return;

	for (auto const &profile : profiles)
	{
		if (profile.exposure_us == exposure_us && profile.fps == fps)
			return;
	}

	profiles.push_back({ exposure_us, fps });
}

static std::vector<ExposureProfile> make_exposure_profiles(CameraControlLimits const &limits)
{
	std::vector<ExposureProfile> profiles;

	int min_us = std::max(1, limits.exposure_min_us);

	add_profile_unique(profiles, min_us, 40);

	if (min_us < 100)
		add_profile_unique(profiles, (min_us + 100) / 2, 40);

	add_profile_unique(profiles, 100, 40);
	add_profile_unique(profiles, 250, 40);
	add_profile_unique(profiles, 500, 40);
	add_profile_unique(profiles, 750, 40);
	add_profile_unique(profiles, 1000, 40);
	add_profile_unique(profiles, 2500, 40);
	add_profile_unique(profiles, 5000, 40);
	add_profile_unique(profiles, 10000, 40);
	add_profile_unique(profiles, 15000, 40);
	add_profile_unique(profiles, 20000, 40);
	add_profile_unique(profiles, 25000, 40);
	add_profile_unique(profiles, 50000, 20);
	add_profile_unique(profiles, 100000, 10);
	add_profile_unique(profiles, 250000, 4);
	add_profile_unique(profiles, 500000, 2);
	add_profile_unique(profiles, 900000, 1);
	add_profile_unique(profiles, 1000000, 1);

	std::sort(profiles.begin(), profiles.end(),
			  [](ExposureProfile const &a, ExposureProfile const &b) {
				  if (a.exposure_us != b.exposure_us)
					  return a.exposure_us < b.exposure_us;
				  return a.fps > b.fps;
			  });

	return profiles;
}

static int find_nearest_profile_index(std::vector<ExposureProfile> const &profiles, int exposure_us)
{
	int best_index = 0;
	int best_error = std::abs(profiles[0].exposure_us - exposure_us);

	for (int i = 1; i < static_cast<int>(profiles.size()); i++)
	{
		int error = std::abs(profiles[i].exposure_us - exposure_us);
		if (error < best_error)
		{
			best_error = error;
			best_index = i;
		}
	}

	return best_index;
}

static void apply_auto_exposure(RPiCamApp &app, Options const *options, CameraControlLimits const &limits)
{
	libcamera::ControlList cl(libcamera::controls::controls);

	double fps = options->Get().framerate.value_or(30.0);
	int64_t requested_frame_time_us = frame_time_us_for_fps(fps);
	int64_t frame_time_us = std::clamp(requested_frame_time_us,
									   limits.frame_duration_min_us,
									   limits.frame_duration_max_us);

	cl.set(libcamera::controls::ExposureTimeMode, libcamera::controls::ExposureTimeModeAuto);
	cl.set(libcamera::controls::AnalogueGainMode, libcamera::controls::AnalogueGainModeAuto);

	std::array<int64_t, 2> frame_duration_limits = { frame_time_us, frame_time_us };
	cl.set(libcamera::controls::FrameDurationLimits,
		   libcamera::Span<const int64_t, 2>(frame_duration_limits));

	app.SetControls(cl);

	if (options->Get().verbose > 0)
	{
		double requested_fps = fps > 0.0 ? fps : 30.0;
		double effective_fps = 1000000.0 / static_cast<double>(frame_time_us);

		std::fprintf(stderr, "cam-preview: exposure auto, effective %.2f fps (frame %ld us)",
					 effective_fps, static_cast<long>(frame_time_us));

		if (frame_time_us != requested_frame_time_us)
		{
			std::fprintf(stderr, " [requested %.2f fps, frame %ld us]",
						 requested_fps, static_cast<long>(requested_frame_time_us));
		}

		std::fprintf(stderr, "\n");
		std::fflush(stderr);
	}
}

static void apply_manual_exposure_profile(RPiCamApp &app, Options const *options,
										  CameraControlLimits const &limits,
										  std::vector<ExposureProfile> const &profiles,
										  int index)
{
	index = std::clamp(index, 0, static_cast<int>(profiles.size()) - 1);

	ExposureProfile const &profile = profiles[index];

	int requested_exposure_us = profile.exposure_us;
	int64_t requested_frame_time_us = 1000000 / profile.fps;

	int64_t frame_time_us = std::clamp(requested_frame_time_us,
									   limits.frame_duration_min_us,
									   limits.frame_duration_max_us);

	int exposure_us = std::clamp(requested_exposure_us,
								 limits.exposure_min_us,
								 limits.exposure_max_us);

	if (static_cast<int64_t>(exposure_us) > frame_time_us)
		exposure_us = static_cast<int>(std::max<int64_t>(limits.exposure_min_us, frame_time_us));

	libcamera::ControlList cl(libcamera::controls::controls);

	cl.set(libcamera::controls::ExposureTimeMode, libcamera::controls::ExposureTimeModeManual);
	cl.set(libcamera::controls::ExposureTime, exposure_us);

	std::array<int64_t, 2> frame_duration_limits = { frame_time_us, frame_time_us };
	cl.set(libcamera::controls::FrameDurationLimits,
		   libcamera::Span<const int64_t, 2>(frame_duration_limits));

	app.SetControls(cl);

	if (options->Get().verbose > 0)
	{
		double effective_fps = 1000000.0 / static_cast<double>(frame_time_us);

		std::fprintf(stderr,
					 "cam-preview: exposure manual %d us / effective %.2f fps (frame %ld us) [profile %d/%zu]",
					 exposure_us, effective_fps, static_cast<long>(frame_time_us),
					 index + 1, profiles.size());

		if (exposure_us != requested_exposure_us || frame_time_us != requested_frame_time_us)
		{
			std::fprintf(stderr, " [requested profile %d us / %d fps, frame %ld us]",
						 requested_exposure_us, profile.fps,
						 static_cast<long>(requested_frame_time_us));
		}

		std::fprintf(stderr, "\n");
		std::fflush(stderr);
	}
}

static void handle_preview_commands(RPiCamApp &app, Options const *options,
									CameraControlLimits const &limits,
									std::vector<ExposureProfile> const &profiles,
									int &exposure_index)
{
	unsigned int commands = app.GetAndClearPreviewCommands();

	if (!commands)
		return;

	if ((commands & PREVIEW_COMMAND_FIT_FILL_IGNORED) && options->Get().verbose > 0)
	{
		std::fprintf(stderr,
					 "cam-preview: SPACE ignored; Fit/Fill identical for current stream/display aspect\n");
		std::fflush(stderr);
	}

	if (commands & PREVIEW_COMMAND_EXPOSURE_AUTO)
	{
		exposure_index = AUTO_EXPOSURE_INDEX;
		apply_auto_exposure(app, options, limits);
		return;
	}

	if (commands & PREVIEW_COMMAND_EXPOSURE_DEFAULT)
	{
		exposure_index = find_nearest_profile_index(profiles, 20000);
		apply_manual_exposure_profile(app, options, limits, profiles, exposure_index);
		return;
	}

	if (commands & PREVIEW_COMMAND_EXPOSURE_UP)
	{
		if (exposure_index == AUTO_EXPOSURE_INDEX)
			exposure_index = find_nearest_profile_index(profiles, 25000);
		else
			exposure_index = std::min(exposure_index + 1, static_cast<int>(profiles.size()) - 1);

		apply_manual_exposure_profile(app, options, limits, profiles, exposure_index);
		return;
	}

	if (commands & PREVIEW_COMMAND_EXPOSURE_DOWN)
	{
		if (exposure_index == AUTO_EXPOSURE_INDEX)
			exposure_index = find_nearest_profile_index(profiles, 15000);
		else
			exposure_index = std::max(exposure_index - 1, 0);

		apply_manual_exposure_profile(app, options, limits, profiles, exposure_index);
		return;
	}
}

enum class ViewfinderPolicy
{
	Fast,
	Full,
};

static ViewfinderPolicy g_viewfinder_policy = ViewfinderPolicy::Fast;
static void print_cam_preview_help()
{
	std::fprintf(stderr,
				 "\n"
				 "cam-preview options:\n"
				 "  --debug           Enable libcamera diagnostics and detailed output.\n"
				 "  --vf fast|full    Viewfinder/FOV policy for cam-preview.\n"
				 "                    fast = fast full-FOV preview, default.\n"
				 "                    full = full-resolution full-FOV preview, slower.\n"
				 "                    full is mainly useful on 4K / larger-than-FHD displays.\n"
				 "                    Explicit --viewfinder-mode overrides --vf.\n"
				 "\n");
}

static bool parse_vf_value(std::string const &value)
{
	if (value == "fast")
	{
		g_viewfinder_policy = ViewfinderPolicy::Fast;
		return true;
	}

	if (value == "full" || value == "fullres" || value == "full-res")
	{
		g_viewfinder_policy = ViewfinderPolicy::Full;
		return true;
	}

	std::fprintf(stderr, "cam-preview: invalid --vf value '%s' (expected fast or full)\n",
				 value.c_str());
	return false;
}

static bool parse_cam_preview_args(std::vector<std::string> const &args)
{
	for (std::size_t i = 1; i < args.size(); i++)
	{
		std::string const &arg = args[i];

		if (arg == "--help" || arg == "-h")
			continue;

		if (arg == "--vf")
		{
			if (i + 1 >= args.size())
			{
				std::fprintf(stderr, "cam-preview: --vf requires value fast or full\n");
				return false;
			}

			if (!parse_vf_value(args[i + 1]))
				return false;

			i++;
			continue;
		}

		if (arg.rfind("--vf=", 0) == 0)
		{
			if (!parse_vf_value(arg.substr(5)))
				return false;
		}
	}

	return true;
}

static std::vector<std::string> remove_cam_preview_only_args(std::vector<std::string> const &args)
{
	std::vector<std::string> filtered;
	filtered.reserve(args.size());

	for (std::size_t i = 0; i < args.size(); i++)
	{
		std::string const &arg = args[i];

		if (arg == "--vf")
		{
			if (i + 1 < args.size())
				i++;
			continue;
		}

		if (arg.rfind("--vf=", 0) == 0 || arg == "--debug")
			continue;

		filtered.push_back(arg);
	}

	return filtered;
}

static void set_default_full_fov_viewfinder_mode(RPiCamApp &app, Options *options)
{
	if (!options->Get().viewfinder_mode_string.empty())
		return;

	Mode selected_mode;
	char const *policy_name = nullptr;

	if (g_viewfinder_policy == ViewfinderPolicy::Full)
	{
		selected_mode = app.GetFullResFullFovSensorMode();
		policy_name = "full-resolution full-FOV";
	}
	else
	{
		selected_mode = app.GetFastFullFovSensorMode();
		policy_name = "fast full-FOV";
	}

	if (!selected_mode.width || !selected_mode.height)
		return;

	options->Set().viewfinder_mode = selected_mode;

	if (options->Get().verbose >= 2)
	{
		std::fprintf(stderr, "cam-preview: default %s viewfinder mode %s\n",
					 policy_name, selected_mode.ToString().c_str());

		if (g_viewfinder_policy == ViewfinderPolicy::Fast)
		{
			std::fprintf(stderr,
						 "cam-preview: use --vf full for slower full-resolution preview on 4K / >FHD displays\n");
		}

		std::fflush(stderr);
	}
}


static int event_loop(RPiCamApp &app)
{
	Options *options = app.GetOptions();

	app.OpenCamera();
	set_default_full_fov_viewfinder_mode(app, options);
	app.ConfigureViewfinder();
	app.StartCamera();
	if (options->Get().verbose > 0)
	{
		StreamInfo stream;
		app.ViewfinderStream(&stream);
		std::fprintf(stderr, "cam-preview %s | %s | %ux%u %s\n", VERSION,
					 app.CameraId().c_str(), stream.width, stream.height, stream.pixel_format.toString().c_str());
		std::fprintf(stderr, "Controls: Q/Esc close; + / - adjust exposure; 0 automatic exposure.\n");
	}

	auto start_time = std::chrono::high_resolution_clock::now();
	CameraControlLimits control_limits = read_camera_control_limits(app, options);
	std::vector<ExposureProfile> exposure_profiles = make_exposure_profiles(control_limits);
	int exposure_index = AUTO_EXPOSURE_INDEX;

	for (unsigned int count = 0;; count++)
	{
		RPiCamApp::Msg msg = app.Wait();

		if (msg.type == RPiCamApp::MsgType::Timeout)
		{
			LOG_ERROR("ERROR: Device timeout detected, attempting a restart!!!");
			app.StopCamera();
			app.StartCamera();
			continue;
		}

		if (msg.type == RPiCamApp::MsgType::Quit)
			return 0;

		if (msg.type != RPiCamApp::MsgType::RequestComplete)
			throw std::runtime_error("unrecognised message!");

		LOG(2, "Viewfinder frame " << count);

		auto now = std::chrono::high_resolution_clock::now();

		if (options->Get().timeout && (now - start_time) > options->Get().timeout.value)
			return 0;

		handle_preview_commands(app, options, control_limits, exposure_profiles, exposure_index);

		CompletedRequestPtr &completed_request = std::get<CompletedRequestPtr>(msg.payload);
		app.ShowPreview(completed_request, app.ViewfinderStream());
	}
}

int main(int argc, char *argv[])
{

	std::vector<std::string> raw_args;
	raw_args.reserve(static_cast<std::size_t>(argc));
	for (int i = 0; i < argc; i++)
		raw_args.emplace_back(argv[i]);

	if (!parse_cam_preview_args(raw_args))
		return 1;

	bool debug = std::find(raw_args.begin() + 1, raw_args.end(), "--debug") != raw_args.end();
	bool show_help = false;
	for (auto const &arg : raw_args)
	{
		if (arg == "--help" || arg == "-h")
		{
			show_help = true;
			break;
		}
	}

	std::vector<std::string> filtered_args = remove_cam_preview_only_args(raw_args);
	std::vector<char *> filtered_argv;
	filtered_argv.reserve(filtered_args.size() + 1);
	for (auto &arg : filtered_args)
		filtered_argv.push_back(arg.data());
	filtered_argv.push_back(nullptr);

	argc = static_cast<int>(filtered_args.size());
	argv = filtered_argv.data();

	if (show_help)
		print_cam_preview_help();


	try
	{
		setenv("LIBCAMERA_LOG_LEVELS", debug ? "*:DEBUG" : "*:WARN", debug);

		std::vector<std::string> effective_args = make_effective_args(argc, argv, debug);
		std::vector<char *> effective_argv;

		for (std::string &arg : effective_args)
			effective_argv.push_back(arg.data());

		effective_argv.push_back(nullptr);

		RPiCamApp app;
		Options *options = app.GetOptions();

		if (options->Parse(static_cast<int>(effective_args.size()), effective_argv.data()))
		{
			if (debug || options->Get().verbose >= 2)
				options->Get().Print();

			return event_loop(app);
		}
		if (options->Get().version && !options->Get().help)
			std::printf("cam-preview version: %s\n", VERSION);
	}
	catch (std::exception const &e)
	{
		LOG_ERROR("ERROR: *** " << e.what() << " ***");
		return 1;
	}

	return 0;
}
