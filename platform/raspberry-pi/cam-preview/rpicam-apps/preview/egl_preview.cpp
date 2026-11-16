/* SPDX-License-Identifier: BSD-2-Clause */
/*
 * Copyright (C) 2020, Raspberry Pi (Trading) Ltd.
 *
 * egl_preview.cpp - X/EGL-based preview window.
 */

#include <atomic>
#include <map>
#include <string>

// Include libcamera stuff before X11, as X11 #defines both Status and None
// which upsets the libcamera headers.

#include "core/options.hpp"

#include "preview.hpp"

#include <libdrm/drm_fourcc.h>

#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>
// We don't use Status below, so we could consider #undefining it here.
// We do use None, so if we had to #undefine it we could replace it by zero
// in what follows below.

#include <epoxy/egl.h>
#include <epoxy/gl.h>

class EglPreview : public Preview
{
public:
	EglPreview(Options const *options);
	~EglPreview();
	virtual void SetInfoText(const std::string &text) override;
	// Display the buffer. You get given the fd back in the BufferDoneCallback
	// once its available for re-use.
	virtual void Show(int fd, libcamera::Span<uint8_t> span, StreamInfo const &info) override;
	// Reset the preview window, clearing the current buffers and being ready to
	// show new ones.
	virtual void Reset() override;
	// Check if the window manager has closed the preview.
	virtual bool Quit() override;
	virtual unsigned int GetAndClearCommands() override;
	// Return the maximum image size allowed.
	virtual void MaxImageSize(unsigned int &w, unsigned int &h) const override
	{
		w = max_image_width_;
		h = max_image_height_;
	}

private:
	struct Buffer
	{
		Buffer() : fd(-1)
		{
		}
		int fd;
		size_t size;
		StreamInfo info;
		GLuint texture;
	};
	void makeWindow(char const *name);
	void makeBuffer(int fd, size_t size, StreamInfo const &info, Buffer &buffer);
	::Display *display_;
	EGLDisplay egl_display_;
	Window window_;
	EGLContext egl_context_;
	EGLSurface egl_surface_;
	std::map<int, Buffer> buffers_; // map the DMABUF's fd to the Buffer
	int last_fd_;
	bool first_time_;
	std::atomic<bool> fill_mode_;
	std::atomic<bool> rotate_180_;
	std::atomic<bool> fit_fill_available_;
	std::atomic<bool> render_geometry_dirty_;
	std::atomic<unsigned int> pending_commands_;
	Atom wm_delete_window_;
	// size of preview window
	int x_;
	int y_;
	int width_;
	int height_;
	unsigned int max_image_width_;
	unsigned int max_image_height_;
};

static GLint compile_shader(GLenum target, const char *source)
{
	GLuint s = glCreateShader(target);
	glShaderSource(s, 1, (const GLchar **)&source, NULL);
	glCompileShader(s);

	GLint ok;
	glGetShaderiv(s, GL_COMPILE_STATUS, &ok);

	if (!ok)
	{
		GLchar *info;
		GLint size;

		glGetShaderiv(s, GL_INFO_LOG_LENGTH, &size);
		info = (GLchar *)malloc(size);

		glGetShaderInfoLog(s, size, NULL, info);
		throw std::runtime_error("failed to compile shader: " + std::string(info) + "\nsource:\n" +
								 std::string(source));
	}

	return s;
}

static GLint link_program(GLint vs, GLint fs)
{
	GLint prog = glCreateProgram();
	glAttachShader(prog, vs);
	glAttachShader(prog, fs);
	glLinkProgram(prog);

	GLint ok;
	glGetProgramiv(prog, GL_LINK_STATUS, &ok);
	if (!ok)
	{
		/* Some drivers return a size of 1 for an empty log.  This is the size
		 * of a log that contains only a terminating NUL character.
		 */
		GLint size;
		GLchar *info = NULL;
		glGetProgramiv(prog, GL_INFO_LOG_LENGTH, &size);
		if (size > 1)
		{
			info = (GLchar *)malloc(size);
			glGetProgramInfoLog(prog, size, NULL, info);
		}

		throw std::runtime_error("failed to link: " + std::string(info ? info : "<empty log>"));
	}

	return prog;
}

static bool gl_setup(int width, int height, int window_width, int window_height, bool fill_mode, bool rotate_180)
{
	float vertex_w_factor;
	float vertex_h_factor;
	float tex_w_factor;
	float tex_h_factor;

	float image_aspect = width / (float)height;
	float window_aspect = window_width / (float)window_height;
	constexpr float ASPECT_EPSILON = 0.01f;
	float aspect_diff = image_aspect > window_aspect ?
						image_aspect - window_aspect :
						window_aspect - image_aspect;
	bool fit_fill_available = aspect_diff >= ASPECT_EPSILON;
	bool effective_fill_mode = fill_mode && fit_fill_available;

	if (effective_fill_mode)
	{
		// Fill the preview window using render-time cropping only.
		// Do not change the camera stream or reconfigure the camera.
		vertex_w_factor = 1.0f;
		vertex_h_factor = 1.0f;
		tex_w_factor = 1.0f;
		tex_h_factor = 1.0f;

		if (image_aspect < window_aspect)
		{
			// Camera image is taller/narrower than the window: crop top/bottom.
			float visible_h_fraction = image_aspect / window_aspect;
			tex_h_factor = 1.0f / visible_h_fraction;
		}
		else if (image_aspect > window_aspect)
		{
			// Camera image is wider than the window: crop left/right.
			float visible_w_fraction = window_aspect / image_aspect;
			tex_w_factor = 1.0f / visible_w_fraction;
		}
	}
	else
	{
		// Fit mode: keep the whole camera image visible.
		float w_factor = width / (float)window_width;
		float h_factor = height / (float)window_height;
		float max_dimension = std::max(w_factor, h_factor);

		vertex_w_factor = w_factor / max_dimension;
		vertex_h_factor = h_factor / max_dimension;
		tex_w_factor = vertex_w_factor;
		tex_h_factor = vertex_h_factor;
	}

	char vs[512];
	snprintf(vs, sizeof(vs),
			 "attribute vec4 pos;\n"
			 "varying vec2 texcoord;\n"
			 "\n"
			 "void main() {\n"
			 "  gl_Position = pos;\n"
			 "  float tx = pos.x / %f + 0.5;\n"
			 "  float ty = 0.5 - pos.y / %f;\n"
			 "  texcoord.x = %s;\n"
			 "  texcoord.y = %s;\n"
			 "}\n",
			 2.0 * tex_w_factor, 2.0 * tex_h_factor,
			 rotate_180 ? "1.0 - tx" : "tx",
			 rotate_180 ? "1.0 - ty" : "ty");
	vs[sizeof(vs) - 1] = 0;
	GLint vs_s = compile_shader(GL_VERTEX_SHADER, vs);
	const char *fs = "#extension GL_OES_EGL_image_external : enable\n"
					 "precision mediump float;\n"
					 "uniform samplerExternalOES s;\n"
					 "varying vec2 texcoord;\n"
					 "void main() {\n"
					 "  gl_FragColor = texture2D(s, texcoord);\n"
					 "}\n";
	GLint fs_s = compile_shader(GL_FRAGMENT_SHADER, fs);
	GLint prog = link_program(vs_s, fs_s);

	glUseProgram(prog);

	static float verts[8];
	verts[0] = -vertex_w_factor;
	verts[1] = -vertex_h_factor;
	verts[2] =  vertex_w_factor;
	verts[3] = -vertex_h_factor;
	verts[4] =  vertex_w_factor;
	verts[5] =  vertex_h_factor;
	verts[6] = -vertex_w_factor;
	verts[7] =  vertex_h_factor;

	glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, verts);
	glEnableVertexAttribArray(0);

	return fit_fill_available;
}

EglPreview::EglPreview(Options const *options) : Preview(options), last_fd_(-1), first_time_(true), fill_mode_(false), rotate_180_(false), fit_fill_available_(false), render_geometry_dirty_(true), pending_commands_(PREVIEW_COMMAND_NONE)
{
	display_ = XOpenDisplay(NULL);
	if (!display_)
		throw std::runtime_error("Couldn't open X display");

	egl_display_ = eglGetDisplay(display_);
	if (!egl_display_)
		throw std::runtime_error("eglGetDisplay() failed");

	EGLint egl_major, egl_minor;

	if (!eglInitialize(egl_display_, &egl_major, &egl_minor))
		throw std::runtime_error("eglInitialize() failed");

	x_ = options_->Get().preview_x;
	y_ = options_->Get().preview_y;
	width_ = options_->Get().preview_width;
	height_ = options_->Get().preview_height;
	makeWindow("rpicam-app");

	// gl_setup() has to happen later, once we're sure we're in the display thread.
}

EglPreview::~EglPreview()
{
	EglPreview::Reset();
	eglDestroyContext(egl_display_, egl_context_);
}

static void no_border(Display *display, Window window)
{
	static const unsigned MWM_HINTS_DECORATIONS = (1 << 1);
	static const int PROP_MOTIF_WM_HINTS_ELEMENTS = 5;

	typedef struct
	{
		unsigned long flags;
		unsigned long functions;
		unsigned long decorations;
		long inputMode;
		unsigned long status;
	} PropMotifWmHints;

	PropMotifWmHints motif_hints;
	Atom prop, proptype;
	unsigned long flags = 0;

	/* setup the property */
	motif_hints.flags = MWM_HINTS_DECORATIONS;
	motif_hints.decorations = flags;

	/* get the atom for the property */
	prop = XInternAtom(display, "_MOTIF_WM_HINTS", True);
	if (!prop)
	{
		/* something went wrong! */
		return;
	}

	/* not sure this is correct, seems to work, XA_WM_HINTS didn't work */
	proptype = prop;

	XChangeProperty(display, window, /* display, window */
					prop, proptype, /* property, type */
					32, /* format: 32-bit datums */
					PropModeReplace, /* mode */
					(unsigned char *)&motif_hints, /* data */
					PROP_MOTIF_WM_HINTS_ELEMENTS /* nelements */
	);
}

void EglPreview::makeWindow(char const *name)
{
	int screen_num = DefaultScreen(display_);
	XSetWindowAttributes attr;
	unsigned long mask;
	Window root = RootWindow(display_, screen_num);
	int screen_width = DisplayWidth(display_, screen_num);
	int screen_height = DisplayHeight(display_, screen_num);

	// Default behaviour here is to use a 1024x768 window.
	if (width_ == 0 || height_ == 0)
	{
		width_ = 1024;
		height_ = 768;
	}

	if (options_->Get().fullscreen || x_ + width_ > screen_width || y_ + height_ > screen_height)
	{
		x_ = y_ = 0;
		width_ = DisplayWidth(display_, screen_num);
		height_ = DisplayHeight(display_, screen_num);
	}

	static const EGLint attribs[] = { EGL_RED_SIZE,	 1, EGL_GREEN_SIZE,		 1,
									  EGL_BLUE_SIZE, 1, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
									  EGL_NONE };
	EGLConfig config;
	EGLint num_configs;
	if (!eglChooseConfig(egl_display_, attribs, &config, 1, &num_configs))
		throw std::runtime_error("couldn't get an EGL visual config");

	EGLint vid;
	if (!eglGetConfigAttrib(egl_display_, config, EGL_NATIVE_VISUAL_ID, &vid))
		throw std::runtime_error("eglGetConfigAttrib() failed\n");

	XVisualInfo visTemplate = {};
	visTemplate.visualid = (VisualID)vid;
	int num_visuals;
	XVisualInfo *visinfo = XGetVisualInfo(display_, VisualIDMask, &visTemplate, &num_visuals);

	/* window attributes */
	attr.background_pixel = 0;
	attr.border_pixel = 0;
	attr.colormap = XCreateColormap(display_, root, visinfo->visual, AllocNone);
	attr.event_mask = StructureNotifyMask | ExposureMask | KeyPressMask;
	/* XXX this is a bad way to get a borderless window! */
	mask = CWBackPixel | CWBorderPixel | CWColormap | CWEventMask;

	window_ = XCreateWindow(display_, root, x_, y_, width_, height_, 0, visinfo->depth, InputOutput, visinfo->visual,
							mask, &attr);

	if (options_->Get().fullscreen)
		no_border(display_, window_);

	/* set hints and properties */
	{
		XSizeHints sizehints;
		sizehints.x = x_;
		sizehints.y = y_;
		sizehints.width = width_;
		sizehints.height = height_;
		sizehints.flags = USSize | USPosition;
		XSetNormalHints(display_, window_, &sizehints);
		XSetStandardProperties(display_, window_, name, name, None, (char **)NULL, 0, &sizehints);
	}

	eglBindAPI(EGL_OPENGL_ES_API);

	static const EGLint ctx_attribs[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
	egl_context_ = eglCreateContext(egl_display_, config, EGL_NO_CONTEXT, ctx_attribs);
	if (!egl_context_)
		throw std::runtime_error("eglCreateContext failed");

	XFree(visinfo);

	XMapWindow(display_, window_);

	// This stops the window manager from closing the window, so we get an event instead.
	wm_delete_window_ = XInternAtom(display_, "WM_DELETE_WINDOW", False);
	XSetWMProtocols(display_, window_, &wm_delete_window_, 1);

	egl_surface_ = eglCreateWindowSurface(egl_display_, config, reinterpret_cast<EGLNativeWindowType>(window_), NULL);
	if (!egl_surface_)
		throw std::runtime_error("eglCreateWindowSurface failed");

	// We have to do eglMakeCurrent in the thread where it will run, but we must do it
	// here temporarily so as to get the maximum texture size.
	eglMakeCurrent(egl_display_, EGL_NO_SURFACE, EGL_NO_SURFACE, egl_context_);
	int max_texture_size = 0;
	glGetIntegerv(GL_MAX_TEXTURE_SIZE, &max_texture_size);
	max_image_width_ = max_image_height_ = max_texture_size;
	// This "undoes" the previous eglMakeCurrent.
	eglMakeCurrent(egl_display_, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
}

static void get_colour_space_info(std::optional<libcamera::ColorSpace> const &cs, EGLint &encoding, EGLint &range)
{
	encoding = EGL_ITU_REC601_EXT;
	range = EGL_YUV_NARROW_RANGE_EXT;

	if (cs == libcamera::ColorSpace::Sycc)
		range = EGL_YUV_FULL_RANGE_EXT;
	else if (cs == libcamera::ColorSpace::Smpte170m)
		/* all good */;
	else if (cs == libcamera::ColorSpace::Rec709)
		encoding = EGL_ITU_REC709_EXT;
	else
		LOG(1, "EglPreview: unexpected colour space " << libcamera::ColorSpace::toString(cs));
}

void EglPreview::makeBuffer(int fd, size_t size, StreamInfo const &info, Buffer &buffer)
{
	if (first_time_)
	{
		// This stuff has to be delayed until we know we're in the thread doing the display.
		if (!eglMakeCurrent(egl_display_, egl_surface_, egl_surface_, egl_context_))
			throw std::runtime_error("eglMakeCurrent failed");
		fit_fill_available_.store(gl_setup(info.width, info.height, width_, height_,
										   fill_mode_.load(), rotate_180_.load()));
		first_time_ = false;
		render_geometry_dirty_.store(false);
	}

	buffer.fd = fd;
	buffer.size = size;
	buffer.info = info;

	EGLint encoding, range;
	get_colour_space_info(info.colour_space, encoding, range);

	EGLint attribs[] = { EGL_WIDTH,
						 static_cast<EGLint>(info.width),
						 EGL_HEIGHT,
						 static_cast<EGLint>(info.height),
						 EGL_LINUX_DRM_FOURCC_EXT,
						 DRM_FORMAT_YUV420,
						 EGL_DMA_BUF_PLANE0_FD_EXT,
						 fd,
						 EGL_DMA_BUF_PLANE0_OFFSET_EXT,
						 0,
						 EGL_DMA_BUF_PLANE0_PITCH_EXT,
						 static_cast<EGLint>(info.stride),
						 EGL_DMA_BUF_PLANE1_FD_EXT,
						 fd,
						 EGL_DMA_BUF_PLANE1_OFFSET_EXT,
						 static_cast<EGLint>(info.stride * info.height),
						 EGL_DMA_BUF_PLANE1_PITCH_EXT,
						 static_cast<EGLint>(info.stride / 2),
						 EGL_DMA_BUF_PLANE2_FD_EXT,
						 fd,
						 EGL_DMA_BUF_PLANE2_OFFSET_EXT,
						 static_cast<EGLint>(info.stride * info.height + (info.stride / 2) * (info.height / 2)),
						 EGL_DMA_BUF_PLANE2_PITCH_EXT,
						 static_cast<EGLint>(info.stride / 2),
						 EGL_YUV_COLOR_SPACE_HINT_EXT,
						 encoding,
						 EGL_SAMPLE_RANGE_HINT_EXT,
						 range,
						 EGL_NONE };

	EGLImage image = eglCreateImageKHR(egl_display_, EGL_NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT, NULL, attribs);
	if (!image)
		throw std::runtime_error("failed to import fd " + std::to_string(fd));

	glGenTextures(1, &buffer.texture);
	glBindTexture(GL_TEXTURE_EXTERNAL_OES, buffer.texture);
	glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
	glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
	glEGLImageTargetTexture2DOES(GL_TEXTURE_EXTERNAL_OES, image);

	eglDestroyImageKHR(egl_display_, image);
}

void EglPreview::SetInfoText(const std::string &text)
{
	if (!text.empty())
		XStoreName(display_, window_, text.c_str());
}

void EglPreview::Show(int fd, libcamera::Span<uint8_t> span, StreamInfo const &info)
{
	Buffer &buffer = buffers_[fd];
	if (buffer.fd == -1)
		makeBuffer(fd, span.size(), info, buffer);

	glClearColor(0, 0, 0, 0);
	glClear(GL_COLOR_BUFFER_BIT);

	glBindTexture(GL_TEXTURE_EXTERNAL_OES, buffer.texture);
	if (render_geometry_dirty_.exchange(false))
	{
		fit_fill_available_.store(gl_setup(info.width, info.height, width_, height_,
										   fill_mode_.load(), rotate_180_.load()));
	}

	glDrawArrays(GL_TRIANGLE_FAN, 0, 4);
	EGLBoolean success [[maybe_unused]] = eglSwapBuffers(egl_display_, egl_surface_);
	if (last_fd_ >= 0)
		done_callback_(last_fd_);
	last_fd_ = fd;
}

void EglPreview::Reset()
{
	for (auto &it : buffers_)
		glDeleteTextures(1, &it.second.texture);
	buffers_.clear();
	last_fd_ = -1;
	eglMakeCurrent(egl_display_, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
	first_time_ = true;
}

unsigned int EglPreview::GetAndClearCommands()
{
	return pending_commands_.exchange(PREVIEW_COMMAND_NONE);
}

bool EglPreview::Quit()
{
	XEvent event;

	while (XCheckTypedWindowEvent(display_, window_, ClientMessage, &event))
	{
		if (static_cast<Atom>(event.xclient.data.l[0]) == wm_delete_window_)
			return true;
	}

	// cam-preview usability: Esc/Q exits the preview window.
	//
	// Keep this local to the EGL preview backend. Do not forward arbitrary
	// key events into RPiCamApp and do not reconfigure the camera from here.
	KeyCode esc_key = XKeysymToKeycode(display_, XK_Escape);
	KeyCode q_key = XKeysymToKeycode(display_, XK_q);
	KeyCode capital_q_key = XKeysymToKeycode(display_, XK_Q);
	KeyCode space_key = XKeysymToKeycode(display_, XK_space);
	KeyCode r_key = XKeysymToKeycode(display_, XK_r);
	KeyCode capital_r_key = XKeysymToKeycode(display_, XK_R);

	while (XCheckWindowEvent(display_, window_, KeyPressMask, &event))
	{
		if (event.type != KeyPress)
			continue;

		KeySym keysym = NoSymbol;
		char key_text[8];
		XLookupString(&event.xkey, key_text, sizeof(key_text), &keysym, nullptr);

		if (keysym == XK_plus || keysym == XK_KP_Add)
			pending_commands_.fetch_or(PREVIEW_COMMAND_EXPOSURE_UP);
		else if (keysym == XK_minus || keysym == XK_KP_Subtract)
			pending_commands_.fetch_or(PREVIEW_COMMAND_EXPOSURE_DOWN);
		else if (keysym == XK_period || keysym == XK_KP_Decimal)
			pending_commands_.fetch_or(PREVIEW_COMMAND_EXPOSURE_DEFAULT);
		else if (keysym == XK_0 || keysym == XK_KP_0)
			pending_commands_.fetch_or(PREVIEW_COMMAND_EXPOSURE_AUTO);

		if (event.xkey.keycode == esc_key ||
			event.xkey.keycode == q_key ||
			event.xkey.keycode == capital_q_key)
			return true;

		if (event.xkey.keycode == space_key)
		{
			if (!fit_fill_available_.load())
			{
				pending_commands_.fetch_or(PREVIEW_COMMAND_FIT_FILL_IGNORED);
			}
			else
			{
				fill_mode_.store(!fill_mode_.load());
				render_geometry_dirty_.store(true);
			}
		}

		if (event.xkey.keycode == r_key || event.xkey.keycode == capital_r_key)
		{
			rotate_180_.store(!rotate_180_.load());
			render_geometry_dirty_.store(true);
		}
	}

	return false;
}

static Preview *Create(Options const *options)
{
	return new EglPreview(options);
}

static RegisterPreview reg("egl", &Create);
